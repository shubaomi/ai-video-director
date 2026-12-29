"""Local media operations. Render only when copying the stream cannot work."""
import json
import subprocess
from fractions import Fraction
from pathlib import Path


def run(args, cwd=None):
    p = subprocess.run(list(map(str, args)), cwd=cwd, capture_output=True,
                       encoding="utf-8", errors="replace", timeout=1800)
    if p.returncode:
        raise ValueError(p.stderr[-1000:] or "media command failed")
    return p.stdout


def ff(args, cwd=None):
    return run(["ffmpeg","-nostdin","-v","error","-xerror","-n",*args],cwd)


def source(path):
    return ["-protocol_whitelist","file","-format_whitelist","mov,matroska,webm,wav,flac,mp3",
            "-i",path]


def probe(path, sound=False, soft=False):
    data = json.loads(run(["ffprobe","-v","error","-show_streams","-show_format",
                           "-count_frames","-show_data_hash","sha256","-of","json",*source(path)]))
    streams = data["streams"]
    video = [s for s in streams if s["codec_type"]=="video"]
    audio = [s for s in streams if s["codec_type"]=="audio"]
    if len(audio)>1 or len(video)!=int(not sound) or (sound and not audio):
        raise ValueError("expected one video and at most one audio, or a standalone audio track")
    dur = float(data["format"]["duration"])
    if dur <= 0:
        raise ValueError("empty asset")
    if sound:
        return dur
    v = video[0]
    if soft:
        if [s["codec_name"] for s in streams if s["codec_type"]=="subtitle"] != ["mov_text"]:
            raise ValueError("missing soft subtitle stream")
    if any(s["codec_type"] not in ("video","audio","subtitle" if soft else "audio") for s in streams):
        raise ValueError("review extra streams before import")
    n = int(v["nb_read_frames"])
    rate = Fraction(v["avg_frame_rate"])
    length = float(v.get("duration",dur))
    if not n or rate <= 0 or abs(length - n/float(rate)) > .055:
        raise ValueError("invalid video clock")
    return dict(frames=n, fps=str(rate), width=v["width"], height=v["height"],
                audio=bool(audio), duration=length, start=float(v.get("start_time",0)),
                audio_duration=float(audio[0].get("duration",dur)) if audio else 0,
                audio_start=float(audio[0].get("start_time",0)) if audio else 0,
                codec=v["codec_name"], sync=abs(dur-length)<.055 and (not audio or
                abs(float(audio[0].get("duration",dur))-length)<.055),
                compat=[v.get(k) for k in ("codec_name","pix_fmt","profile","level",
                        "time_base","extradata_hash","sample_aspect_ratio","color_space",
                        "color_transfer","color_primaries")])


def stream_hash(path, selector="0:v:0"):
    return ff([*source(path),"-map",selector,"-c","copy","-f","hash","-hash","sha256","-"]).strip()


def packets(path):
    data = json.loads(run(["ffprobe","-v","error","-select_streams","v:0",
                           "-show_packets","-show_data_hash","sha256","-show_entries",
                           "packet=pts_time,dts_time,duration_time,data_hash","-of","json",
                           *source(path)]))
    return [(float(p["pts_time"]),float(p["dts_time"]),float(p["duration_time"]),
             p["data_hash"]) for p in data["packets"]]


def signature(path):
    return stream_hash(path), packets(path)


def audit(path, b):
    ff([*source(path),"-map","0:v:0","-map","0:a?","-f","null","-"])
    meta = probe(path,soft=b.get("subtitle_mode")=="soft")
    clock = sorted(x[0] for x in packets(path))
    fps = float(Fraction(b["fps"]))
    if (meta["frames"] != b["frames"] or len(clock) != b["frames"]
            or any(abs(t - i/fps) > .001 for i,t in enumerate(clock))
            or (meta["width"],meta["height"]) != (b["width"],b["height"])
            or not meta["sync"] or abs(meta["audio_start"]) > .055
            or (b["audio"]=="mute" and meta["audio"])
            or (b["audio"] in ("music","dialogue","mix") and not meta["audio"])):
        raise ValueError("output duration/frame/layout/sound mismatch")
    return meta


def subtitles(folder, b):
    cues = list(b.get("captions",[]))
    if b.get("end_text"):
        cues.append(dict(start=b["frames"]-b["end_frames"],end=b["frames"],text=b["end_text"]))
    if not cues:
        return
    def fmt(frame):
        ms = round(1000*frame/Fraction(b["fps"]))
        return f"{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}"
    prev = 0
    with (folder/"text.srt").open("x",encoding="utf8") as f:
        for i,q in enumerate(cues,1):
            a,z,line = q["start"],q["end"],q["text"]
            if (type(a)!=int or type(z)!=int or not prev<=a<z<=b["frames"]
                    or not line.strip() or any(k in line for k in "{}<>\\\r\n")):
                raise ValueError("invalid cue, overlapping captions or nonliteral text")
            f.write(f"{i}\n{fmt(a)} --> {fmt(z)}\n{line}\n\n")
            prev = z


def audio_filter(b, track_index, base):
    mode = b["audio"]
    if mode=="mute":
        return [], []
    duration = float(b["frames"]/Fraction(b["fps"]))
    if mode in ("music","dialogue","mix"):
        music = f"[{track_index}:a]aresample=48000,atrim=duration={duration},asetpts=PTS-STARTPTS"
        if mode=="mix":
            return [music+"[bed]",base+"[bed]amix=inputs=2:duration=first[a]"],["-map","[a]"]
        return [music+"[a]"],["-map","[a]"]
    return [], ["-map",base] if base else []


def aligned_audio(index,meta):
    # Preserve the common source clock before trimming, including sub-frame
    # starts. first_pts inserts leading silence or discards audio preroll.
    delta = meta["audio_start"] - meta["start"]
    return (f"[{index}:a:0]asetpts=PTS-STARTPTS+({delta:.9f})/TB,"
            "aresample=48000:first_pts=0")


def render(folder, out, sources, b, track):
    args,filters,layers = [],[],[]
    fps = Fraction(b["fps"])
    w,h = b["width"],b["height"]
    use_original = b["audio"] in ("keep","mix") and any(s["meta"]["audio"] for s in sources)
    for i,s in enumerate(sources):
        args.extend(source(s["path"]))
        dur = float(s["count"]/fps)
        filters.append(f"[{i}:v]trim=start_frame={s['start']}:end_frame={s['stop']},"
                       f"setpts=PTS-STARTPTS,fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease,"
                       f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]")
        layers.append(f"[v{i}]")
        if use_original:
            if s["meta"]["audio"]:
                offset = float(s["start"]/Fraction(s["meta"]["fps"]))
                seq = aligned_audio(i,s["meta"])+f",atrim=start={offset},asetpts=PTS-STARTPTS,apad"
            else:
                seq = "anullsrc=r=48000:cl=stereo"
            filters.append(seq+f",atrim=duration={dur}[a{i}]")
            layers.append(f"[a{i}]")
    base = "[original]" if use_original else ""
    filters.append("".join(layers)+f"concat=n={len(sources)}:v=1:a={int(use_original)}[movie]"+base)
    if track:
        args.extend(source(track))
    af, amap = audio_filter(b,len(sources),base)
    filters += af
    sub_args = []
    if b.get("subtitle_mode")=="soft":
        args.extend(["-protocol_whitelist","file","-f","srt","-i","text.srt"])
        sub_args = ["-map",f"{len(sources)+int(bool(track))}:s:0","-c:s","mov_text"]
    elif (folder/"text.srt").exists():
        filters.append("[movie]subtitles=text.srt:force_style='FontName=Microsoft YaHei,FontSize=18,MarginV=20'[v]")
    video = "[v]" if filters[-1].endswith("[v]") else "[movie]"
    ff([*args,"-filter_complex",";".join(filters),"-map",video,*amap,*sub_args,
        "-c:v","libx264","-crf","17","-preset","medium","-r",str(fps),
        "-c:a","aac","-b:a","192k","-movflags","+faststart",out],folder)

def copy_streams(folder, out, sources, b, track):
    if len(sources)==1:
        args = source(sources[0]["path"])
    else:
        with (folder/"concat.txt").open("x",encoding="utf8") as f:
            for i,s in enumerate(sources):
                # No user-controlled path or directives in the demuxer script.
                file = folder/f"part{i}.mp4"
                ff([*source(s["path"]),"-map","0:v:0","-c:v","copy",file])
                f.write(f"file '{file.name}'\n")
                # MP4 container duration can round 81/16 seconds up to 5063 ms.
                # Give concat the exact frame clock so rounding never shifts a cut.
                f.write(f"duration {float(s['count']/Fraction(b['fps'])):.9f}\n")
        args = ["-protocol_whitelist","file","-f","concat","-safe","1",
                "-auto_convert","0","-i","concat.txt"]
    if track:
        args.extend(source(track))
    sub_args = []
    if b.get("subtitle_mode")=="soft":
        args.extend(["-protocol_whitelist","file","-f","srt","-i","text.srt"])
        sub_args = ["-map",f"{1+int(bool(track))}:s:0","-c:s","mov_text"]
    filters, amap = audio_filter(b,1,"0:a:0" if sources[0]["meta"]["audio"] else "")
    if len(sources)>1 and b["audio"]=="keep" and any(s["meta"]["audio"] for s in sources):
        # AAC priming at each cut must not shift video packets or accumulate gaps.
        base = 1 + int(bool(sub_args))
        labels = []
        for i,s in enumerate(sources):
            duration = s["meta"]["duration"]
            if s["meta"]["audio"]:
                args.extend(source(s["path"]))
                start = aligned_audio(base,s["meta"])+",apad"
                base += 1
            else:
                start = "anullsrc=r=48000:cl=stereo"
            labels.append(f"[piece{i}]")
            filters.append(start+f",atrim=duration={duration},asetpts=PTS-STARTPTS"+labels[-1])
        filters.append("".join(labels)+f"concat=n={len(sources)}:v=0:a=1[joined]")
        amap = ["-map","[joined]"]
    if filters:
        args.extend(["-filter_complex",";".join(filters)])
    ff([*args,"-map","0:v:0",*amap,*sub_args,"-c:v","copy","-c:a","aac" if filters else "copy",
        "-movflags","+faststart",out],folder)
    actual = packets(out)
    cursor = 0
    offset = 0
    for s in sources:
        expected = packets(s["path"])
        for pts,dts,duration,h in expected:
            a,btime,c,got = actual[cursor]
            if got!=h or max(abs(a-pts-offset),abs(btime-dts-offset),abs(c-duration))>.0001:
                raise ValueError("video packet or timestamp changed")
            cursor += 1
        offset += float(s["count"]/Fraction(b["fps"]))
    if cursor!=len(actual):
        raise ValueError("unexpected packets")
    for i in range(len(sources)):
        (folder/f"part{i}.mp4").unlink(missing_ok=True)
    (folder/"concat.txt").unlink(missing_ok=True)


def strategy(sources,b):
    if b.get("end_text") or (b.get("captions") and b.get("subtitle_mode")!="soft") or b["audio"]=="mix":
        return "render"
    for s in sources:
        m = s["meta"]
        if (m["codec"]!="h264" or not m["sync"] or abs(m["start"])>.001
                or s["start"]!=0 or s["stop"]!=m["frames"]
                or (m["width"],m["height"])!=(b["width"],b["height"])
                or Fraction(m["fps"])!=Fraction(b["fps"])):
            return "render"
    if len(sources)>1:
        if any(s["meta"]["compat"]!=sources[0]["meta"]["compat"] for s in sources):
            return "render"
        return "concat_copy"
    if b["audio"]=="keep" and not b.get("captions") and sources[0]["path"].suffix.lower()==".mp4":
        return "direct"
    return "remux"
