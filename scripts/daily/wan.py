"""Manual, serial HF personal-free batches. No scheduler, fallbacks or automatic selection."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import time
import urllib.request

SKILL = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(SKILL))
from scripts import director as d, router, shot, zerogpu as z

POOL = "hf-zerogpu-personal-free"
HOST = "https://upsampler-wan-2-2-14b-text-to-video.hf.space"
HUB = "https://huggingface.co"
COST = 50


def validate(user, quota):
    d.need(user.get("type") == "user" and user.get("isPro") is False
           and user.get("orgs") == [] and isinstance(user.get("id"), str)
           and user["id"].strip(), "personal free account required")
    left = quota.get("current")
    d.need(quota.get("base") == 300 and quota.get("overquotaUsed") in (None, 0)
           and type(left) in (int, float) and math.isfinite(left) and 0 <= left <= 300,
           "unverified quota")
    reset = quota.get("resetsAt")
    if reset is not None:
        stamp = datetime.fromisoformat(reset)
        d.need(stamp.tzinfo is not None, "ambiguous reset")
        reset = stamp.astimezone(timezone.utc).isoformat()
    return router.digest([POOL, user["id"]]), dict(remaining_s=left, reset_utc=reset)


def account():
    import httpx
    from huggingface_hub import constants
    from huggingface_hub.utils import build_hf_headers

    d.need(constants.ENDPOINT == HUB and not any(os.getenv(name) for name in
           ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HF_BILL_TO", "HF_DEBUG")),
           "unexpected account environment")
    headers = build_hf_headers(token=True)
    d.need(not any("bill-to" in k.lower() for k in headers), "billing override")
    auth = headers["authorization"]
    with httpx.Client(base_url=HUB, headers={"Authorization": auth},
                      follow_redirects=False, timeout=15) as hub:
        user = hub.get("/api/whoami-v2").raise_for_status().json()
        quota = hub.get("/api/spaces/zero-gpu/quota").raise_for_status().json()
        identity, info = validate(user, quota)
        return identity, info, auth


def open_space(req):
    return urllib.request.build_opener(z.NoRedirect()).open(req, timeout=150)


@contextmanager
def transport(auth, session, prompt=None):
    """Private to this single-thread CLI. Scope proxy credentials to exactly one order."""
    d.need(z.WAN.host == HOST and re.fullmatch("[0-9a-f]{32}", session), "invalid target")
    sent = False

    def request(url, body=None):
        nonlocal sent
        if body is not None:
            d.need(not sent and prompt and url == HOST + "/gradio_api/queue/join"
                   and body == dict(data=z.shot_payload(prompt), fn_index=0, session_hash=session),
                   "unexpected submission")
            sent = True
        elif url != HOST + "/gradio_api/queue/data?session_hash=" + session:
            z.file_url(url, z.WAN)
        return open_space(urllib.request.Request(
            url, data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "X-HF-Authorization": auth}))

    original = z.request
    try:
        z.request = request
        yield
    finally:
        z.request = original


def slot(root, sid):
    return d.local(d.order_folder(root, sid), "00000000")


def valid_media(media):
    return (media["frames"] == 81 and media["fps"] in ("16", "16/1")
            and media["sync"] and not media["audio"]
            and (media["height"], media["width"]) == z.WAN.size)


def ledger(root):
    states = {}
    files = {}
    base = d.local(root, ".local/wan")
    if not base.exists():
        return states, files
    for folder in base.iterdir():
        d.need(re.fullmatch("[a-f0-9]{64}", folder.name), "invalid ledger")
        for entry in sorted(d.local(base, folder.name).iterdir()):
            d.need(re.fullmatch("[0-9]{8}", entry.name), "invalid slot")
            order = d.local(folder, entry.name)
            pending = d.read(order, "pending.json")
            state = "reconcile"
            if d.local(order, "result.json").exists():
                result = d.read(order, "result.json")
                d.need(result["request"] == pending["request"], "result mismatch")
                if result["state"] == "failed":
                    state = "failed"
                elif result["state"] == "ready" and d.local(order, "receipt.json").exists():
                    receipt = d.read(order, "receipt.json")
                    path = d.local(order, "shot.mp4")
                    d.need(receipt["request"] == pending["request"] and receipt["state"] == "received"
                           and receipt["file"] == path.name and receipt["sha256"] == d.sha(path),
                           "bad receipt")
                    if pending.get("pool") != POOL or valid_media(receipt["media"]):
                        state = "review"
                        files[folder.name] = str(path)
            d.need(states.get(folder.name, "failed") == "failed", "conflicting orders")
            states[folder.name] = state
    return states, files


def scan(root, *, all_models=False, independent=False, ledger_root=None):
    d.need(not root.is_symlink() and not root.is_junction()
           and not root.resolve().is_relative_to(SKILL), "separate project required")
    plan = d.plan(root)
    project = d.brief(root)
    nodes = d.read(root, "shots.json")["shots"]
    d.need(router.digest([project, nodes]) == plan["fingerprint"], "project changed")
    states, files = ledger(ledger_root or root)
    holds = {}
    review_files = {}
    eligible = []
    scenes = set()
    pending = set(plan.get("pending", []))
    blocked = "reconcile" in states.values()
    for node in nodes:
        sid, scene = node["shot_id"], node["scene_id"]
        prev = scene in scenes
        if sid in pending:
            scenes.add(scene)
        reason = states.get(router.digest(sid))
        if reason and "local_design" in node:
            raise ValueError("local shot conflicts with prior order in ledger")
        if node.get("asset") and sid not in pending:
            continue
        if reason:
            holds[sid] = reason
            if reason == "review" and not node.get("asset"):
                review_files[sid] = files[router.digest(sid)]
        elif (blocked and not independent) or plan["route"] != "review" or plan.get("joins_to_check"):
            holds[sid] = "project_hold"
        elif node.get("asset") or node["review"] != "planned":
            holds[sid] = "review"
        elif "local_design" in node:
            holds[sid] = "create_local"
        elif node.get("request_shot") or node.get("request_project"):
            holds[sid] = "linked_order"
        elif prev:
            holds[sid] = "previous_shot"
        elif (not all_models and node["model"] != z.WAN.model) or not node.get("public_prompt"):
            holds[sid] = "model_or_prompt"
        else:
            # Structural shortlist only. shot.prepare validates disclosure fields before preview.
            eligible.append(sid)
    return dict(state="reconcile" if blocked else "offline", eligible=eligible,
                holds=holds, review_files=review_files, fingerprint=plan["fingerprint"],
                missing=plan.get("missing", []))


def preview(root, ids):
    report = scan(root)
    d.need(1 <= len(ids) <= 6 and len(set(ids)) == len(ids)
           and set(ids) <= set(report["eligible"]), "invalid or unavailable shots")
    proposals = [shot.prepare(root, sid) for sid in ids]
    d.need(all(p["gpu_seconds"] == COST and p["cash_limit"] == p["attachments"] == 0
               for p in proposals), "spec changed")
    return dict(pool=POOL, host=HOST, fingerprint=report["fingerprint"], shots=proposals)


def check(root, ids):
    plan = preview(root, ids)
    service = z.probe(z.WAN)
    d.need(service["reservation_s"] == COST, "cost changed")
    identity, info, _ = account()
    return dict(state="check_only", **info, **plan, batch=router.digest([identity, plan]),
                fits=min(len(ids), int(info["remaining_s"] // COST)))


def fetch_order(order, key, sid):
    reply = z.recover(order, key, z.WAN, name="shot.mp4")
    summary = dict(state=reply["state"], shot=sid)
    if reply["state"] == "received":
        media = reply["media"]
        d.need(valid_media(media), "timing drift")
        summary.update(file=str(order / "shot.mp4"), sha256=reply["sha256"])
    elif reply["state"] == "failed":
        summary["reason"] = reply.get("reason", "unknown")
    return summary


def collect(root, sid):
    order = slot(root, sid)
    record = d.read(order, "pending.json")
    key = record["request"]
    d.need(record.get("pool") == POOL and key == router.digest([POOL, record["content_digest"]]),
           "wrong pool or request")
    if not d.local(order, "event.json").exists():
        return dict(state="reconcile", shot=sid)
    if d.local(order, "receipt.json").exists():
        d.need(d.read(order, "result.json")["state"] == "ready", "missing original result")
        return fetch_order(order, key, sid)
    identity, _, auth = account()
    d.need(record.get("identity") == identity, "check original account")
    with transport(auth, record["session"]):
        return fetch_order(order, key, sid)


def place(root, proposal, service, identity, info, auth):
    """Single transport boundary shared by the checked batch and bounded dispatcher."""
    sid = proposal["shot"]
    d.need(service["reservation_s"] == proposal["gpu_seconds"] == COST
           and info["remaining_s"] >= COST and proposal["cash_limit"] == proposal["attachments"] == 0,
           "unverified order")
    order = slot(root, sid)
    key = router.digest([POOL, proposal["request"]])
    session = secrets.token_hex(16)
    order.mkdir(parents=True, exist_ok=False)
    d.write(order/"pending.json", model=z.WAN.model, request=key, content_digest=proposal["request"],
            session=session, identity=identity, created=time.time(), provider="wan",
            pool=POOL, scope="public_text_only", service=service, free_before_s=info["remaining_s"])
    try:
        with transport(auth, session, proposal["public_prompt"]):
            event = z.submit(session, z.WAN, prompt=proposal["public_prompt"])
            d.write(order/"event.json", request=key, event=event)
            return fetch_order(order, key, sid)
    except Exception as exc:
        return dict(state="reconcile", shot=sid, error=type(exc).__name__)


def execute(root, ids, batch):
    plan = preview(root, ids)
    received = []
    for proposal in plan["shots"]:
        sid = proposal["shot"]
        report = scan(root)
        d.need(report["fingerprint"] == plan["fingerprint"] and sid in report["eligible"]
               and shot.prepare(root, sid) == proposal, "project changed")
        service = z.probe(z.WAN)
        d.need(service["reservation_s"] == COST, "cost changed")
        identity, info, auth = account()
        d.need(batch == router.digest([identity, plan]), "review batch or account again")
        if info["remaining_s"] < COST:
            return dict(state="insufficient", received=received, **info)
        d.need(router.digest([d.brief(root), d.read(root, "shots.json")["shots"]])
               == plan["fingerprint"], "project changed during account check")
        result = place(root, proposal, service, identity, info, auth)
        if result["state"] != "received":
            return dict(**result, received=received)
        received.append(result)
    return dict(state="review", received=received)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root", type=Path)
    parser.add_argument("--shots", nargs="+")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--execute", metavar="CHECKED_BATCH")
    mode.add_argument("--collect", metavar="SHOT")
    args = parser.parse_args()
    if args.collect is not None:
        d.need(not args.shots and not args.root.is_symlink() and not args.root.is_junction()
               and not args.root.resolve().is_relative_to(SKILL), "invalid collection")
        return collect(args.root, args.collect)
    if args.execute is not None:
        return execute(args.root, args.shots or [], args.execute)
    if args.check:
        return check(args.root, args.shots or [])
    return preview(args.root, args.shots) if args.shots else scan(args.root)


if __name__ == "__main__":
    try:
        outcome = main()
    except Exception as exc:
        outcome = dict(state="blocked", error=type(exc).__name__)
    print(json.dumps(outcome, ensure_ascii=False))
    raise SystemExit(2 if outcome.get("state") in ("blocked", "reconcile", "failed") else 0)
