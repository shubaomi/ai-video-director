"""One opt-in, public text-only Wan shot. Default: offline preview."""
import argparse
import json
import re
import secrets
import time
from pathlib import Path

if __package__:
    from . import director as d, router, zerogpu as z
else:
    import director as d
    import router
    import zerogpu as z


def prepare(root, sid):
    project = d.brief(root)
    report = d.plan(root)
    d.need(report["route"] == "review" and sid in report["pending"]
           and not report.get("joins_to_check"), "resolve plan before generation")
    shots = d.read(root, "shots.json")["shots"]
    index = next(i for i, item in enumerate(shots) if item["shot_id"] == sid)
    node = shots[index]
    d.need(node["model"] == z.WAN.model and node["review"] == "planned"
           and not node.get("asset") and node["beats"], "expected a planned Wan shot")
    if index and shots[index-1]["scene_id"] == node["scene_id"]:
        d.need(shots[index-1]["shot_id"] not in report["pending"],
               "review preceding performance first")
    prompt = node["public_prompt"]
    # Only a separately authored, user-approved field can leave the project.
    # Heuristics catch common mistakes, not all personal information.
    d.need(isinstance(prompt, str) and 1 <= len(prompt.strip()) <= 1800
           and prompt.isprintable() and not re.search(
               r"(?i)(?:https?:|file:|[/\\]|@|bearer\s|api[_ -]?key|(?:sk-|hf_)\w{8})", prompt),
           "check public prompt for private content")
    model = z.WAN
    data = z.shot_payload(prompt)
    key = router.digest([project["project_id"], sid, node["scene_id"], node["cast"],
                         model.space, model.model, model.revision, data])
    return dict(state="dry_run", request=key, shot=sid, public_prompt=prompt,
                model=model.model, space=model.space, revision=model.revision,
                seconds=data[4], size=data[1], negative_prompt=data[3], steps=data[2],
                guidance=data[5:7], seed=data[7], randomize_seed=data[8],
                gpu_seconds=z.seconds(model),
                remaining=None, cash_limit=0, attachments=0)


def run(root, sid, *, execute=None, resume=None):
    d.need(d.ID.fullmatch(sid) and not (execute and resume), "invalid arguments")
    d.need(not root.is_symlink() and not root.is_junction()
           and not root.resolve().is_relative_to(Path(__file__).resolve().parents[1]),
           "use a separate project")
    if resume is None:
        preview = prepare(root, sid)
        if execute is None:
            return preview
        d.need(execute == preview["request"], "request changed; review again")
    key = execute or resume
    d.need(re.fullmatch("[a-f0-9]{64}", key), "invalid request digest")
    # Numbered directories implement a per-shot compare-and-create reservation.
    # An interrupted reservation with no receipt blocks new versions, never expires.
    folder = ".local/wan/" + router.digest(sid)
    base = d.local(root, folder)
    entries = sorted(base.iterdir()) if base.exists() else []
    for slot in entries:
        d.need(re.fullmatch(r"\d{8}", slot.name), "unexpected ledger entry")
        order = d.local(root, folder + "/" + slot.name)
        prior = d.read(order, "pending.json")["request"]
        if prior == key:
            return collect(root, order, key)
        if resume is None:
            result = d.read(order, "result.json") if d.local(order, "result.json").exists() else {}
            d.need(result.get("request") == prior and result.get("state") == "failed",
                   "previous request unresolved or successful; review it first")

    d.need(execute is not None, "no matching order to resume")
    service = z.probe(z.WAN)
    d.need(prepare(root, sid) == preview, "plan changed; preview again")
    order = d.local(root, folder + f"/{len(entries):08d}")
    order.mkdir(parents=True, exist_ok=False)
    session = secrets.token_hex(16)
    d.write(order/"pending.json", request=key, session=session, created=time.time(),
            service=service, scope="public_text_only")
    event = z.submit(session, z.WAN, prompt=preview["public_prompt"])
    d.write(order/"event.json", request=key, event=event)
    return collect(root, order, key)


def collect(root, order, key):
    reply = z.recover(order, key, z.WAN, name="shot.mp4")
    if reply["state"] == "received":
        reply["file"] = (order / "shot.mp4").relative_to(root.resolve()).as_posix()
    return reply


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("shot_id")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--execute-free", metavar="APPROVED_DIGEST")
    modes.add_argument("--resume", metavar="REQUEST_DIGEST")
    args = parser.parse_args()
    try:
        outcome = run(args.root, args.shot_id, execute=args.execute_free, resume=args.resume)
    except Exception as exc:
        outcome = dict(state="blocked" if not (args.execute_free or args.resume) else "reconcile",
                       error=type(exc).__name__, http=getattr(exc, "code", None))
        if type(exc) is ValueError and not (args.execute_free or args.resume):
            outcome["reason"] = str(exc)
    print(json.dumps(outcome, ensure_ascii=False))
    raise SystemExit(0 if outcome["state"] in ("dry_run", "received") else 2)
