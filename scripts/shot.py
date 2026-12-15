"""Free public text routing. One separately approved, pinned shot per submission."""
import argparse
import json
import re
import secrets
import time
from pathlib import Path

if __package__:
    from . import bigmodel as bm, director as d, router, zerogpu as z
else:
    import bigmodel as bm
    import director as d
    import router
    import zerogpu as z


def planned(root, sid):
    project = d.brief(root)
    report = d.plan(root)
    d.need(report["route"] == "review" and sid in report["pending"]
           and not report.get("joins_to_check"), "resolve plan before generation")
    shots = d.read(root, "shots.json")["shots"]
    index = next(i for i, item in enumerate(shots) if item["shot_id"] == sid)
    node = shots[index]
    d.need("local_design" not in node, "local creation is not a provider request")
    d.need(node["review"] == "planned" and not node.get("asset") and node["beats"],
           "expected a planned shot")
    for other in shots:
        if other["scene_id"] == node["scene_id"]:
            d.need(node["model"] != "auto-free" or not other.get("asset"),
                   "pin model before importing media")
    d.need(not any(s["scene_id"] == node["scene_id"] and s["shot_id"] in report["pending"]
                   for s in shots[:index]), "review preceding performance first")
    prompt = node["public_prompt"]
    # Only a separately authored, user-approved field can leave the project.
    # Heuristics catch common mistakes, not all personal information.
    d.need(isinstance(prompt, str) and 1 <= len(prompt.strip()) <= 1800
           and prompt.isprintable() and not re.search(
               r"(?i)(?:https?:|file:|[/\\]|@|bearer\s|api[_ -]?key|(?:sk-|hf_)\w{8})", prompt),
           "check public prompt for private content")
    return project, node


def proposal(project, node, chosen):
    if chosen == bm.MODEL:
        return bm.preview(project, node)
    d.need(chosen == z.WAN.model, "pin an allowed model")
    model, sid, prompt = z.WAN, node["shot_id"], node["public_prompt"]
    data = z.shot_payload(prompt)
    key = router.digest([project["project_id"], sid, node["scene_id"], node["cast"],
                         model.space, model.model, model.revision, data])
    return dict(state="dry_run", request=key, shot=sid, public_prompt=prompt,
                model=model.model, space=model.space, revision=model.revision,
                seconds=data[4], size=data[1], negative_prompt=data[3], steps=data[2],
                guidance=data[5:7], seed=data[7], randomize_seed=data[8],
                gpu_seconds=z.seconds(model),
                remaining=None, cash_limit=0, attachments=0)


def prepare(root, sid):
    project, node = planned(root, sid)
    return proposal(project, node, node["model"])


def history(root, sid):
    """Read old and new orders in the same quota scope. Never scan other projects."""
    base = d.local(root, ".local/wan")
    blocked = {}
    failed = set()
    now = time.time()
    if not base.exists():
        return blocked, None, failed
    for folder in base.iterdir():
        d.need(re.fullmatch("[a-f0-9]{64}",folder.name), "unexpected ledger folder")
        for slot in d.local(root, ".local/wan/"+folder.name).iterdir():
            d.need(re.fullmatch(r"\d{8}",slot.name), "invalid order")
            order = d.local(root, ".local/wan/"+folder.name+"/"+slot.name)
            p = d.read(order,"pending.json")
            provider = p.get("provider","wan")
            d.need(provider in ("wan","bigmodel","kaggle","flow"), "invalid provider")
            result = d.read(order,"result.json") if d.local(order,"result.json").exists() else {}
            if result:
                d.need(result["request"] == p["request"], "inconsistent order")
            if folder.name == router.digest(sid) and result.get("state") != "failed":
                received = d.local(order,"receipt.json").exists()
                return blocked, dict(state="review" if received else "reconcile",
                                     provider=provider, request=p["request"]), failed
            if folder.name == router.digest(sid):
                failed.add(p["request"])
                if provider in ("kaggle", "flow"):
                    return blocked, dict(state="failed", provider=provider, request=p["request"]), failed
            reason = result.get("reason")
            if result.get("state") == "failed" and reason in (
                    "quota","rate limit","busy","billing_block"):
                wait = 86400 if reason in ("quota","billing_block") else 60
                if now < p["created"] + wait:
                    if provider not in blocked or wait > 60:
                        blocked[provider] = reason.replace(" ","_")
    return blocked, None, failed


def recommend(root, sid, check=False):
    project, node = planned(root, sid)
    reasons, prior, failed = history(root, sid)
    if prior:
        return prior
    candidates = [("wan",z.WAN.model,z.probe),("bigmodel",bm.MODEL,bm.probe)]
    if not bm.configured():
        reasons.setdefault("bigmodel","no_key")
    if len(node["public_prompt"]) > 512:
        reasons.setdefault("bigmodel","prompt_length")
    for name, model, probe in candidates:
        if node["model"] not in ("auto-free", model):
            reasons[name] = "model_lock"
        if name in reasons:
            continue
        result = proposal(project, node, model)
        if result["request"] in failed:
            reasons[name] = "failed_request"
            continue
        # Only public deployment / price metadata. No prompt or key in a probe.
        if check:
            try:
                evidence = probe(z.WAN) if name == "wan" else probe()
            except Exception:
                reasons[name] = "probe_failed"
                continue
        result.update(provider=name, reasons=reasons, requires_pin=node["model"] != model,
                      check=evidence if check else "offline")
        return result
    return dict(state="blocked", reasons=reasons, cash_limit=0)


def run(root, sid, *, execute=None, resume=None, route=False, check=False,
        verified_zero_spend=False):
    d.need(d.ID.fullmatch(sid) and not (execute and resume), "invalid arguments")
    d.need(not root.is_symlink() and not root.is_junction()
           and not root.resolve().is_relative_to(Path(__file__).resolve().parents[1]),
           "use a separate project")
    if route or check:
        d.need(not execute and not resume, "routing cannot submit")
        return recommend(root, sid, check)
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
        record = d.read(order, "pending.json")
        d.need(record.get("provider") not in ("kaggle", "flow"), "use original channel")
        prior = record["request"]
        if prior == key:
            return collect(root, order, key)
        if resume is None:
            result = d.read(order, "result.json") if d.local(order, "result.json").exists() else {}
            d.need(result.get("request") == prior and result.get("state") == "failed",
                   "previous request unresolved or successful; review it first")

    d.need(execute is not None, "no matching order to resume")
    provider = preview.get("provider","wan")
    reasons, prior_order, _ = history(root,sid)
    d.need(not prior_order and provider not in reasons, "provider cooling down or previous order")
    if provider == "bigmodel":
        d.need(bm.configured(), "missing local BigModel credential")
        d.need(verified_zero_spend is True, "verify provider-side no-charge protection first")
        service = bm.probe()
    else:
        service = z.probe(z.WAN)
    d.need(prepare(root, sid) == preview, "plan changed; preview again")
    order = d.local(root, folder + f"/{len(entries):08d}")
    order.mkdir(parents=True, exist_ok=False)
    session = secrets.token_hex(16)
    d.write(order/"pending.json", request=key, session=session, created=time.time(),
            service=service, scope="public_text_only", provider=provider)
    if provider == "bigmodel":
        bm.submit(order, key, preview["public_prompt"])
        return collect(root, order, key)
    event = z.submit(session, z.WAN, prompt=preview["public_prompt"])
    d.write(order/"event.json", request=key, event=event)
    return collect(root, order, key)


def collect(root, order, key):
    pending = d.read(order, "pending.json")
    provider = pending.get("provider", "wan")
    d.need(provider in ("wan", "bigmodel") and pending["request"] == key, "invalid order")
    reply = (bm.recover(order,key) if provider == "bigmodel"
             else z.recover(order, key, z.WAN, name="shot.mp4"))
    if reply["state"] == "received":
        reply["file"] = (order / "shot.mp4").relative_to(root.resolve()).as_posix()
    return reply


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("shot_id")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--route-free", action="store_true")
    modes.add_argument("--check-free", action="store_true")
    modes.add_argument("--execute-free", metavar="APPROVED_DIGEST")
    modes.add_argument("--resume", metavar="REQUEST_DIGEST")
    parser.add_argument("--verified-zero-spend", action="store_true",
                        help="Attest provider-side spending is disabled for this Flash account")
    args = parser.parse_args()
    try:
        outcome = run(args.root, args.shot_id, execute=args.execute_free, resume=args.resume,
                      route=args.route_free, check=args.check_free,
                      verified_zero_spend=args.verified_zero_spend)
    except Exception as exc:
        outcome = dict(state="blocked" if not (args.execute_free or args.resume) else "reconcile",
                       error=type(exc).__name__, http=getattr(exc, "code", None))
        if type(exc) is ValueError and not (args.execute_free or args.resume):
            outcome["reason"] = str(exc)
    print(json.dumps(outcome, ensure_ascii=False))
    raise SystemExit(0 if outcome["state"] in ("dry_run", "received") else 2)
