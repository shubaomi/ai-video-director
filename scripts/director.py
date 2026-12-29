"""AI video director: project contracts and immutable local delivery."""
import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

if __package__:
    from . import media, router
else:
    import media
    import router

ACT = ("intent","anticipation","gaze","contact","weight","reaction","settle")
CHECKS = ("rights","story","performance","joins","first_last","text","audio")
ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
STILLS = {".webp":"webp_pipe", ".jpg":"jpeg_pipe", ".jpeg":"jpeg_pipe", ".png":"png_pipe"}


def need(ok, why):
    if not ok:
        raise ValueError(why)


def local(root, name):
    need(isinstance(name,str) and name and not any(
        s in ("",".","..") or s.endswith((" ",".")) or
        re.search(r'[\x00-\x1f:\\*?"<>|]',s) or
        re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?",s)
        for s in name.split("/")), "invalid relative path")
    root = root.resolve()
    p = root
    for part in name.split("/"):
        p = p/part
        need(not p.is_symlink() and not p.is_junction(), "linked path")
    need(p.resolve().is_relative_to(root), "outside project")
    return p


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def write(path, /, **fields):
    with path.open("x",encoding="utf8") as f:
        json.dump(dict(schema_version=1,**fields),f,ensure_ascii=False,indent=2)


def read(root, name):
    data = json.loads(local(root,name).read_text(encoding="utf-8-sig"))
    need(isinstance(data,dict) and type(data.get("schema_version")) is int
         and data["schema_version"]==1, "unknown schema: "+name)
    return data


def init(root, name, example=False):
    need(ID.fullmatch(name), "project id")
    target = dict(deliverable="master",timeline_owner="director",fps="24/1",
                  frames=0,width=1280,height=720,required=[],forbidden=[],audio="keep")
    shots = []
    if example:
        if __package__:
            from .zerogpu import WAN
        else:
            from zerogpu import WAN
        target.update(deliverable="shot",fps="16/1",frames=81,width=832,height=480,
                      required=["landing"],audio="mute")
        shots.append(dict(shot_id="S01",scene_id="bench",model=WAN.model,cast="seed-v1",
                          entry="on edge",exit="on moss",beats=["landing"],review="planned",
                          action=dict(intent="show a soft landing",anticipation="wobble",
                                      gaze="focus follows cone",contact="hits moss",
                                      weight="moss compresses",reaction="small bounce",
                                      settle="comes to rest"),
                          public_prompt="A pinecone wobbles on the edge of a wooden bench, "
                                        "falls onto soft green moss, bounces once and settles. "
                                        "One continuous close shot, warm autumn light."))
    root.mkdir(parents=True,exist_ok=False)
    write(root/"project.json",project_id=name,rights="local_only",references=[],brief=target)
    write(root/"shots.json",shots=shots)
    return {"state":"planned","project":str(root)}


def ingest(root, path, rights):
    read(root,"project.json")
    need(rights in ("owned","licensed"),"verify local rights")
    ext = path.suffix.lower()
    need(ext in STILLS or ext in (".mp4",".mov",".webm",".mkv",".wav",".flac",".mp3",
                                 ".json",".md"), "unsupported asset")
    fingerprint = sha(path)
    rel = "source/"+fingerprint+ext
    dest = local(root,rel)
    dest.parent.mkdir(exist_ok=True)
    if not dest.exists():
        with path.open("rb") as src, dest.open("xb") as dst:
            shutil.copyfileobj(src,dst)
    need(sha(dest)==fingerprint,"asset copy mismatch")
    record = dict(path=rel,sha256=fingerprint,bytes=dest.stat().st_size,
                  origin="local_import",rights=rights)
    receipt = local(root,"source/"+router.digest([record,str(path.resolve())])+".origin.json")
    if not receipt.exists():
        write(receipt,original=str(path.resolve()),asset=record)
    return record


def asset(root,item):
    need(item["path"].startswith("source/") and item["rights"] in ("owned","licensed")
         and item["origin"]=="local_import","unknown asset or permission")
    p = local(root,item["path"])
    need(p.is_file() and p.stat().st_size==item["bytes"] and sha(p)==item["sha256"],
         "missing or altered asset")
    return p


def brief(root):
    p = read(root,"project.json")
    b = p["brief"]
    need(ID.fullmatch(p["project_id"]) and p["rights"]=="local_only","local project only")
    for ref in p["references"]:
        asset(root,ref)
    need(b["deliverable"] in ("master","shot") and b["timeline_owner"] in ("editor","director"),
         "unknown owner")
    if b["timeline_owner"]=="editor":
        need(b["deliverable"]=="shot" and b["purpose"] and b["safe_area"] and
             type(b["insert_at"]) is int and b["insert_at"]>=0,"insertion contract")
    need(b["audio"] in ("keep","music","dialogue","mix","mute") and
         bool(b.get("track"))==(b["audio"] in ("music","dialogue","mix")), "audio contract")
    need(all(type(b[k]) is int and b[k]>0 for k in ("width","height","frames")) and
         not b["width"]%2 and not b["height"]%2 and 0<Fraction(b["fps"])<=120,"target")
    need(isinstance(b["required"],list) and b["required"] and
         isinstance(b["forbidden"],list) and
         all(isinstance(s,str) and s.strip() for s in b["required"]+b["forbidden"]),"story")
    need(b.get("subtitle_mode","burn") in ("soft","burn"),"caption mode")
    if b.get("subtitle_mode")=="soft":
        need(b.get("captions") and not b.get("end_text"),"dedication must be burned")
    if b.get("end_text"):
        need(type(b["end_frames"]) is int and 0<b["end_frames"]<=b["frames"],"end frames")
    return p


def changes(root, shots):
    stamps = {s["shot_id"]:router.digest(s) for s in shots}
    previous = local(root,"versions")
    rev = {}
    if previous.exists():
        versions = sorted((p for p in previous.iterdir() if re.fullmatch("[0-9a-f]{64}",p.name)
                           and local(root,f"versions/{p.name}/candidate.json").exists()),
                          key=lambda p:p.stat().st_mtime_ns)
        if versions:
            old = read(root,f"versions/{versions[-1].name}/candidate.json")["shots"]
            delta = set(stamps.items()) ^ set(old.items())
            changed = {k for k,_ in delta}
            if list(old) != list(stamps):
                changed.update(stamps)
            if changed:
                rev = dict(route="partial_revision",changed=sorted(changed),
                           joins=[[a,b] for a,b in zip(stamps,list(stamps)[1:])
                                  if {a,b}&changed])
    return stamps, rev


def review(root, fingerprint):
    if local(root,"review.json").exists():
        r = read(root,"review.json")
        if r["fingerprint"]==fingerprint:
            return r
    return {}


def selection_key(shot):
    """Changing the source or either trim boundary invalidates earlier selection."""
    parts = [shot["shot_id"],shot["asset"]["sha256"],
             shot.get("start",0),shot.get("stop","end")]
    if "local_design" in shot:
        parts.extend([shot["local_design"], shot["action"], shot["model"], shot["cast"],
                      shot.get("motion_required", False), shot["entry"], shot["exit"], shot["beats"]])
    return router.digest(parts)


def order_folder(root, sid):
    need(ID.fullmatch(sid), "invalid shot")
    return local(root, ".local/wan/" + router.digest(sid))


def check_direction(root, s, artwork):
    fields = ACT
    if "local_design" in s:
        need(not order_folder(root, s["shot_id"]).exists(),
             "local shot conflicts with prior order; reconcile original project")
        design = s["local_design"]
        need(isinstance(design, dict) and design.get("focus") in ("visual", "performance")
             and type(s.get("motion_required", False)) is bool
             and all(isinstance(design.get(k), str) and design[k].strip() for k in ("why", "check")),
             "describe local intent and verification: "+s["shot_id"])
        need(s["model"] != "auto-free" and not any(k in s for k in
             ("public_prompt", "public_variants", "request_project", "request_shot")),
             "local design cannot be a provider request")
        if "art" in design:
            art = design["art"]
            need(isinstance(art,dict) and art and art.keys() <= {"first","last","reference"}
                 and ("last" not in art or "first" in art)
                 and all(isinstance(v,str) and v in artwork for v in art.values()),
                 "invalid or missing local artwork: "+s["shot_id"])
        if design["focus"] == "visual":
            fields = ("intent", "change", "settle")
    need(isinstance(s.get("action"), dict) and all(isinstance(v,str) and v.strip() for v in
         [s["entry"],s["exit"],s["model"],s["cast"],*(s["action"].get(k) for k in fields)]),
         "missing performance direction: "+s["shot_id"])


def inspect(root):
    p = brief(root)
    b = p["brief"]
    shots = read(root,"shots.json")["shots"]
    need(isinstance(shots,list),"shot list")
    fingerprint = router.digest([p,shots])
    if review(root,fingerprint).get("decision")=="rejected":
        return dict(route="needs_revision",fingerprint=fingerprint), []
    seen,locks,beats = set(),{},set()
    sources, pending, rejected = [], [], []
    joins = []
    selection_keys = {}
    artwork = {ref["sha256"]:ref for ref in p["references"] if Path(ref["path"]).suffix in STILLS}
    checked = set()
    for s in shots:
        sid,scene = s["shot_id"],s["scene_id"]
        need(ID.fullmatch(sid) and ID.fullmatch(scene) and sid not in seen,"shot id")
        if seen:
            previous = shots[len(seen)-1]
            if (previous["scene_id"] == scene and previous["exit"] != s["entry"]
                    and not (isinstance(s.get("cut_reason"), str) and s["cut_reason"].strip())):
                joins.append([previous["shot_id"], sid])
        seen.add(sid)
        check_direction(root, s, artwork)
        for key in s.get("local_design",{}).get("art",{}).values():
            if key not in checked:
                path = local(root,artwork[key]["path"])
                media.ff(["-protocol_whitelist","file","-f",STILLS[path.suffix],"-i",path,
                          "-map","0:v:0","-frames:v","1","-abort_on","empty_output","-f","null","-"])
                checked.add(key)
        lock = (s["model"],s["cast"])
        need(locks.setdefault(scene,lock)==lock,"scene continuity lock: "+scene)
        need(isinstance(s["beats"],list) and all(isinstance(x,str) and x.strip()
                                                for x in s["beats"]), "shot beats")
        if s.get("review")=="rejected" or set(s["beats"]).intersection(b["forbidden"]):
            rejected.append(sid)
        if not s.get("asset"):
            pending.append(sid)
            continue
        path = asset(root,s["asset"])
        selection_keys[sid] = selection_key(s)
        if (s.get("review")!="selected" or s.get("selection")!=selection_keys[sid]
                or not isinstance(s.get("evidence"),str)
                or not s["evidence"].strip()):
            pending.append(sid)
        meta = media.probe(path)
        if b["audio"] in ("keep","mix") and meta["audio"]:
            need(abs(meta["audio_start"]-meta["start"])<=.055,
                 f"{sid}: source audio offset exceeds 55 ms; align before keeping audio")
        a,z = s.get("start",0),s.get("stop",meta["frames"])
        need(type(a)==type(z)==int and 0<=a<z<=meta["frames"],"shot bounds")
        # FFmpeg fps uses nearest with half ties away from zero, not banker's rounding.
        count = int((z-a)*Fraction(b["fps"])/Fraction(meta["fps"]) + Fraction(1,2))
        need(count>0,"empty shot")
        sources.append(dict(path=path,start=a,stop=z,count=count,meta=meta,shot_id=sid))
        beats.update(s["beats"])
    base = dict(fingerprint=fingerprint,kind=b["deliverable"],selection_keys=selection_keys,
                missing=sorted(set(b["required"])-beats))
    if rejected:
        return dict(base,route="needs_revision",shots=rejected),[]
    if any("local_design" in s for s in shots):
        base["create_local"] = [s["shot_id"] for s in shots
                                if "local_design" in s and not s.get("asset")]
    if joins:
        return dict(base,route="review",pending=pending,joins_to_check=joins),[]
    if pending:
        return dict(base,route="review",pending=pending),[]
    if base["missing"] or sum(s["count"] for s in sources)!=b["frames"]:
        return dict(base,route="incomplete",expected_frames=b["frames"],
                    received_frames=sum(s["count"] for s in sources)),[]
    if b.get("track"):
        dur = media.probe(asset(root,b["track"]),sound=True)
        need(dur+.001>=float(b["frames"]/Fraction(b["fps"])),"short audio track")
    if b["audio"]=="mix":
        need(any(s["meta"]["audio"] for s in sources),"no original sound for mix")
    stamps,rev = changes(root,shots)
    strategy = media.strategy(sources,b)
    route = "assemble" if len(sources)>1 or strategy=="render" else strategy
    return dict(base,route=route,strategy=strategy,shots=stamps,revision=rev),sources


def plan(root):
    return inspect(root)[0]


def build(root):
    report,sources = inspect(root)
    need(sources,"not ready: "+json.dumps(report,ensure_ascii=False))
    b = brief(root)["brief"]
    folder = "versions/"+report["fingerprint"]
    dest = local(root,folder)
    if dest.exists():
        return candidate(root,report)
    dest.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)
        out = stage/"candidate.mp4"
        track = asset(root,b["track"]) if b.get("track") else None
        if report["strategy"]=="direct":
            shutil.copyfile(sources[0]["path"],out)
            need(sha(out)==sha(sources[0]["path"]),"direct copy failed")
        else:
            media.subtitles(stage,b)
            timeline = []
            pos = 0
            for s in sources:
                timeline.append(dict(id=s["shot_id"],src=[s["start"],s["stop"]],
                                     dst=[pos,pos+s["count"]],sha256=sha(s["path"])))
                pos += s["count"]
            write(stage/"timeline.json",fps=b["fps"],segments=timeline)
            if report["strategy"]=="render":
                media.render(stage,out,sources,b,track)
            else:
                media.copy_streams(stage,out,sources,b,track)
        meta = media.audit(out,b)
        need(plan(root)["fingerprint"]==report["fingerprint"],"project changed during assembly")
        result = dict(report,path=folder+"/candidate.mp4",sha256=sha(out),technical=meta,
                      state="reviewed" if report["strategy"]=="direct" else "assembled",
                      pending=list(CHECKS),local_cash=0,upstream_cost="unknown")
        write(stage/"candidate.json",**result)
        stage.rename(dest)
    return result


def candidate(root,report):
    folder = "versions/"+report["fingerprint"]
    data = read(root,folder+"/candidate.json")
    need(all(data[k]==report[k] for k in ("fingerprint","kind","route","strategy","shots"))
         and data["path"]==folder+"/candidate.mp4"
         and sha(local(root,data["path"]))==data["sha256"],"changed candidate")
    return data


def handoff_data(root,r,purpose):
    b = brief(root)["brief"]
    return dict(route="optional_handoff",purpose=purpose,master=r["path"],sha256=r["sha256"],
                timeline_owner="editor",restrictions=b["forbidden"],local_only=True,
                source=[dict(id=s["shot_id"],path=s["asset"]["path"],sha256=s["asset"]["sha256"],
                             start=s.get("start",0),stop=s.get("stop","end"))
                        for s in read(root,"shots.json")["shots"]],
                start=b.get("insert_at",0),stop=b.get("insert_at",0)+b["frames"],
                fps=b["fps"],safe_area=b.get("safe_area"))


def approval(root,fingerprint,digest):
    rv = review(root,fingerprint)
    need(rv.get("decision")=="approved" and rv.get("sha256")==digest
         and all(isinstance(rv.get(k),str) and rv[k].strip() for k in ("reviewer","evidence")) and
         isinstance(rv.get("checks"),dict) and
         all(rv["checks"].get(k) is True for k in CHECKS),"explicit version-bound review required")
    return rv


def current_version(root):
    p = read(root,"project.json")
    shots = read(root,"shots.json")["shots"]
    need(p["rights"]=="local_only","local project only")
    return router.digest([p,shots]),p["brief"]


def verified_delivery(root,fingerprint,kind,digest=None):
    """Read only the approved delivery, never assemble or promote a candidate."""
    folder = "deliveries/"+fingerprint
    need(local(root,folder+"/delivery.json").is_file(),kind+" not delivered")
    saved = read(root,folder+"/delivery.json")
    need(saved.get("kind")==kind and saved.get("fingerprint")==fingerprint
         and saved.get("state")=="delivered" and saved.get("published") is False
         and saved.get("pending")==[] and saved.get("path")==folder+"/"+kind+".mp4"
         and (digest is None or digest==saved.get("sha256"))
         and sha(local(root,saved["path"]))==saved.get("sha256"),"modified delivery")
    current,b = current_version(root)
    need(current==fingerprint and b["deliverable"]==kind,"project changed during reuse")
    need(saved.get("review")==approval(root,current,saved["sha256"]),"conflicting approval")
    if b["timeline_owner"]=="editor":
        name = folder+"/edit-handoff.json"
        need(local(root,name).is_file(),"missing handoff")
        expected = dict(schema_version=1,**handoff_data(root,saved,b["purpose"]))
        need(router.digest(read(root,name))==router.digest(expected),"modified handoff")
    return saved


def deliver(root):
    report = plan(root)
    need(report.get("strategy"),"unselected or rejected")
    r = candidate(root,report)
    rv = approval(root,r["fingerprint"],r["sha256"])
    folder = "deliveries/"+r["fingerprint"]
    dest = local(root,folder)
    name = r["kind"]+".mp4"
    if dest.exists():
        return verified_delivery(root,r["fingerprint"],r["kind"],r["sha256"])
    dest.parent.mkdir(exist_ok=True)
    b = brief(root)["brief"]
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)
        out = stage/name
        shutil.copyfile(local(root,r["path"]),out)
        need(sha(out)==r["sha256"],"delivery hash mismatch")
        media.audit(out,b)
        data = {k:r[k] for k in ("kind","fingerprint","route","strategy","technical",
                                 "sha256","local_cash","upstream_cost")}
        data.update(state="delivered",review=rv,path=folder+"/"+name,pending=[],published=False)
        if b["timeline_owner"]=="editor":
            write(stage/"edit-handoff.json",**handoff_data(root,data,b["purpose"]))
        write(stage/"delivery.json",**data)
        need(current_version(root)[0]==r["fingerprint"] and review(root,r["fingerprint"])==rv,
             "project or approval changed during delivery")
        stage.rename(dest)
    return data


def package(root):
    """Read-only packaging input, with no authority to create or approve a new movie."""
    fingerprint,b = current_version(root)
    need(b["deliverable"]=="master" and b["timeline_owner"]=="director","need a current master")
    r = verified_delivery(root,fingerprint,"master")
    return dict(route="package_only",path=r["path"],sha256=r["sha256"],published=False)


def handoff(root,purpose):
    need(purpose.strip(),"explicit alternative edit purpose required")
    fingerprint,_ = current_version(root)
    r = package(root)
    data = handoff_data(root,r,purpose)
    for shot in read(root,"shots.json")["shots"]:
        asset(root,shot["asset"])
    need(current_version(root)[0]==fingerprint and
         r["path"]=="deliveries/"+fingerprint+"/master.mp4","project changed during handoff")
    approval(root,fingerprint,r["sha256"])
    folder = local(root,"handoffs/"+router.digest(data))
    folder.mkdir(parents=True,exist_ok=False)
    write(folder/"edit-handoff.json",**data)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    cmds = parser.add_subparsers(dest="command",required=True)
    create = cmds.add_parser("init")
    create.add_argument("name")
    create.add_argument("--example",action="store_true",help="offline pinecone storyboard")
    imp = cmds.add_parser("import")
    imp.add_argument("source",type=Path)
    imp.add_argument("--rights",required=True,choices=["owned","licensed"])
    for name in ["plan","build","deliver","package"]:
        cmds.add_parser(name)
    cmds.add_parser("handoff").add_argument("--purpose",required=True)
    mock = cmds.add_parser("route")
    mock.add_argument("--simulate",action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    if args.command=="init":
        result = init(root,args.name,args.example)
    elif args.command=="import":
        result = ingest(root,args.source,args.rights)
    elif args.command=="handoff":
        result = handoff(root,args.purpose)
    elif args.command=="route":
        spec = read(root,"simulation.json")
        providers = [router.Mock(**p) for p in spec["providers"]]
        db = local(root,".local/mock.sqlite")
        if args.simulate:
            db.parent.mkdir(exist_ok=True)
        result = router.route(db,spec["request"],providers,args.simulate)
    else:
        result = {"plan":plan,"build":build,"deliver":deliver,"package":package}[args.command](root)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    try:
        main()
    except (ValueError,KeyError,TypeError,OSError,ZeroDivisionError,media.subprocess.SubprocessError) as exc:
        print(json.dumps(dict(state="blocked",reason=str(exc)),ensure_ascii=False),file=sys.stderr)
        sys.exit(2)
