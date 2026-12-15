"""Optional local raw-frame sink for a whole authored timeline. No code loading."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

if __package__:
    from . import director as d, media
else:
    import director as d
    import media

PIXELS = {"rgb24":3, "bgr24":3, "bgra":4, "rgba":4}


def render(root, name, pixels, stream, sound=None):
    d.need(d.ID.fullmatch(name) and pixels in PIXELS, "invalid cut or pixel format")
    target = d.local(root,"renders/"+name+".mp4")
    if target.exists():
        raise FileExistsError(target)
    project = d.brief(root)
    b = project["brief"]
    d.need(b["audio"] in ("keep","mute"), "use keep or mute for precomposed frames")
    w,h,n = b["width"],b["height"],b["frames"]
    rate = Fraction(b["fps"])
    args = ["ffmpeg","-v","error","-xerror","-nostdin","-n","-f","rawvideo",
            "-pixel_format",pixels,"-video_size",f"{w}x{h}","-framerate",str(rate),
            "-i","pipe:0"]
    if sound is not None:
        track = next((a for a in project["references"] if a["sha256"]==sound),None)
        d.need(track and b["audio"]=="keep", "expected imported soundtrack and keep")
        path = d.asset(root,track)
        d.need(media.probe(path,sound=True)+.001 >= n/rate, "short soundtrack")
        args.extend([*media.source(path),"-map","0:v:0","-map","1:a:0",
                     "-af",f"atrim=duration={float(n/rate):.9f},asetpts=PTS-STARTPTS",
                     "-c:a","aac","-b:a","192k"])
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        tmp = Path(temp)/"render.mp4"
        args.extend(["-c:v","libx264","-preset","veryfast","-crf","15","-pix_fmt",
                     "yuv420p","-movflags","+faststart",str(tmp)])
        with subprocess.Popen(args,stdin=subprocess.PIPE,bufsize=0) as proc:
            try:
                left = n*w*h*PIXELS[pixels]
                while left:
                    chunk = stream.read(min(left,1024*1024))
                    d.need(chunk, "incomplete frame stream")
                    data = memoryview(chunk)
                    while data:
                        written = proc.stdin.write(data)
                        d.need(written, "encoder pipe closed")
                        data = data[written:]
                    left -= len(chunk)
                d.need(not stream.read(1), "extra frame bytes")
                proc.stdin.close()
                d.need(proc.wait(timeout=180)==0,"encoder failed")
            finally:
                # EOF also lets Windows executable shims wait for their child.
                proc.stdin.close()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        meta = media.audit(tmp,b)
        d.need(meta["audio"] == (sound is not None), "unexpected audio layout")
        os.link(tmp,target)  # same filesystem, atomic creation, no overwrite
    return target


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("project",type=Path)
    cli.add_argument("name")
    cli.add_argument("--pixels",choices=PIXELS,required=True)
    cli.add_argument("--sound",help="SHA-256 of an imported audio-only reference")
    a = cli.parse_args()
    try:
        out = render(a.project,a.name,a.pixels,sys.stdin.buffer,a.sound)
        print(json.dumps({"preview":out.name,"sha256":d.sha(out)}))
    except (KeyError,ValueError,OSError,TypeError,subprocess.SubprocessError) as exc:
        cli.error(str(exc))
