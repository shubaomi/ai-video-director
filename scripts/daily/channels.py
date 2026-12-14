"""Quota-aware dispatcher. Only explicit send can start a GPU job; Flow stays in its UI."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import director as d, media, router, shot
from scripts.daily import notebook as nb, wan as w

KG = nb.MODEL + "@" + nb.REVISION
FLOW = "Google-Flow/Veo-3.1-Lite-720p-6s"
MODELS = {w.z.WAN.model: "hf", KG: "kaggle", FLOW: "flow"}
SITE = "https://labs.google/fx/tools/flow"


def cli(*args):
    # Use a trusted absolute install, never an executable from the movie folder or PATH.
    custom = os.environ.get("AVD_KAGGLE_CLI")
    exe = (Path(custom) if custom else
           Path(os.environ.get("LOCALAPPDATA", ""))/"ai-video-director/kaggle-cli/Scripts/kaggle.exe")
    d.need(exe.is_absolute() and exe.is_file() and exe.name in ("kaggle", "kaggle.exe")
           and not any(k.startswith("KAGGLE_") and v for k, v in os.environ.items()),
           "check Kaggle CLI configuration")
    result = subprocess.run([str(exe), *args], stdin=subprocess.DEVNULL, cwd=exe.parent,
                            capture_output=True, timeout=120, check=True)
    return result.stdout.decode("utf-8-sig")


def owner():
    # Official CLI fills the template from its own active account; no secret access.
    with TemporaryDirectory() as tmp:
        cli("kernels", "init", "-p", tmp)
        meta = json.loads((Path(tmp)/"kernel-metadata.json").read_text(encoding="utf-8"))
    name, suffix = meta["id"].split("/")
    d.need(re.fullmatch("[a-zA-Z0-9_-]{1,64}", name) and name.lower() != "none"
           and suffix == "INSERT_KERNEL_SLUG_HERE", "unverified owner")
    return name


def gpu():
    rows = csv.DictReader(cli("quota", "--format", "csv").splitlines())
    row, = [r for r in rows if r.get("resource") == "GPU"]
    vals = [row[k] for k in ("remaining", "total")]
    d.need(all(re.fullmatch(r"[0-9]{1,4}\.[0-9]{2}h", v) for v in vals), "unknown GPU quota")
    left, total = [float(v[:-1]) for v in vals]
    d.need(0 <= left <= total <= 30, "unverified free pool")
    return dict(state="available" if left * 3600 >= nb.LIMIT_S else "insufficient",
                remaining_h=left, total_h=total, timeout_s=nb.LIMIT_S)


def hf():
    _, info, _ = w.account()
    if info["remaining_s"] < w.COST:
        return dict(state="insufficient", **info)
    d.need(w.z.probe(w.z.WAN)["reservation_s"] == w.COST, "HF deployment changed")
    return dict(state="available", **info)


def plan(root, online=False):
    report = w.scan(root, all_models=True)
    statuses = {"flow": dict(state="web_only", site=SITE)}
    for name, inspect in (("hf", hf), ("kaggle", gpu)):
        try:
            statuses[name] = inspect() if online else dict(state="unchecked")
        except Exception as exc:
            statuses[name] = dict(state="unverified", error=type(exc).__name__)
    routes = {}
    for sid in report.pop("eligible"):
        try:
            _, node = shot.planned(root, sid)
        except ValueError:
            report["holds"][sid] = "verify_prompt_or_plan"
            continue
        channel = MODELS.get(node["model"])
        if node["model"] == "auto-free":
            channel = next(("pin:" + k for k in ("hf", "kaggle")
                            if statuses[k]["state"] == "available"), None)
        if not channel:
            report["holds"][sid] = "check_model_or_legacy_route"
        elif online and channel in ("hf", "kaggle") and statuses[channel]["state"] != "available":
            report["holds"][sid] = channel + ":" + statuses[channel]["state"]
        else:
            routes[sid] = channel
    if online and report["state"] == "offline":
        report["state"] = "check_only"
    return dict(**report, channels=statuses, routes=routes, models=MODELS, dispatch=False)


def prepare(root, sid):
    report = w.scan(root, all_models=True)
    d.need(sid in report["eligible"], "check holds")
    _, node = shot.planned(root, sid)
    d.need(node["model"] in MODELS, "pin a supported model first")
    channel = MODELS[node["model"]]
    preview = w.preview(root, [sid]) if channel == "hf" else None
    return proposal(node, node["model"], report["fingerprint"], preview)


def proposal(node, model, fingerprint, preview=None):
    channel = MODELS[model]
    data = dict(provider=channel, model=model, shot=node["shot_id"], public_prompt=node["public_prompt"],
                fingerprint=fingerprint, cash_limit=0, media_uploads=0)
    if channel == "kaggle":
        data.update(timeout_s=nb.LIMIT_S, target="832x480/81@16", accelerator=nb.ACCELERATOR,
                    program=router.digest(nb.make("owner", "slug", node["public_prompt"])))
    elif channel == "flow":
        data.update(site=SITE, count=1, target="1280x720/6s")
    else:
        d.need(preview is not None, "missing HF preview")
        data.update(preview=preview)
    return dict(**data, request=router.digest(data))


def reserve(root, p, **extra):
    d.need(p == prepare(root, p["shot"]), "changed project")
    return reserve_slot(root, p, **extra)


def reserve_slot(root, p, **extra):
    order = w.slot(root, p["shot"])
    order.mkdir(parents=True, exist_ok=False)
    d.write(order/"pending.json", provider=p["provider"], request=p["request"],
            model=p["model"], created=time.time(), **extra)
    return order


def start(root, sid, key):
    p = prepare(root, sid)
    d.need(p["request"] == key and p["provider"] != "flow", "invalid direct order")
    if p["provider"] == "hf":
        checked = w.check(root, [sid])
        d.need(p["preview"] == {k: checked[k] for k in p["preview"]}, "HF request changed")
        return w.execute(root, [sid], checked["batch"])
    return push(root, p)


class Insufficient(ValueError):
    pass


def push(root, p, *, claim=reserve):
    sid, key = p["shot"], p["request"]
    user = owner()
    slug = "avd-" + secrets.token_hex(12)
    bundle = nb.make(user, slug, p["public_prompt"])
    with TemporaryDirectory() as tmp:
        for name, obj in bundle.items():
            with (Path(tmp)/name).open("x", encoding="utf-8") as f:
                json.dump(obj, f)
        quota = gpu()
        if quota["state"] != "available":
            raise Insufficient("GPU unavailable")
        order = claim(root, p, slug=slug, identity=router.digest(user), quota=quota)
        # The nonce is durable before submission. Timeouts never cause another push.
        result = cli("kernels", "push", "-p", tmp, "-t", str(nb.LIMIT_S),
                     "--accelerator", nb.ACCELERATOR)
        d.need("Kernel version 1 successfully pushed." in result and
               f"/{user}/{slug}" in result, "check original job")
        d.write(order/"event.json", request=key, version=1)
        return dict(state="submitted", shot=sid)


def ticket(root, sid, key, credits, cost):
    p = prepare(root, sid)
    d.need(p["provider"] == "flow" and key == p["request"] and cost == 10 and cost <= credits <= 50,
           "verify daily credits and displayed price")
    reserve(root, p, credits=credits, cost=cost)
    return dict(state="web_handoff", **p, dispatch=False)


def record(root, sid):
    d.need(not root.is_symlink() and not root.is_junction()
           and not root.resolve().is_relative_to(w.SKILL), "invalid project")
    order = w.slot(root, sid)
    return order, d.read(order, "pending.json")


def stored(order, key):
    if not d.local(order, "result.json").exists():
        return None
    result = d.read(order, "result.json")
    d.need(result["request"] == key, "mismatched result")
    if result["state"] == "failed":
        return dict(state="failed")
    d.need(result["state"] == "ready", "unresolved")
    if d.local(order, "receipt.json").exists():
        receipt = d.read(order, "receipt.json")
        path = d.local(order, "shot.mp4")
        d.need(receipt["request"] == key and receipt["file"] == path.name
               and receipt["state"] == "received" and receipt["sha256"] == d.sha(path),
               "check original receipt")
        return dict(state="received", file=str(path), sha256=receipt["sha256"])


def save(order, p, source, expected):
    key = p["request"]
    d.need(source.is_absolute() and source.suffix.lower() == ".mp4" and source.is_file()
           and not source.is_symlink() and source.stat().st_size <= 96 * 1024 * 1024,
           "check file")
    raw = source.read_bytes()
    d.need(raw[4:8] == b"ftyp" and hashlib.sha256(raw).hexdigest() == expected, "changed file")
    meta = media.probe(source)
    d.need(meta["sync"] and meta["frames"] > 1, "invalid media")
    if p["provider"] == "kaggle":
        d.need(w.valid_media(meta), "Kaggle spec changed")
    else:
        d.need((meta["width"], meta["height"]) == (1280, 720)
               and abs(meta["duration"] - 6) < .15, "Flow spec changed")
    media.ff([*media.source(source), "-f", "null", "-"])
    d.need(d.sha(source) == expected, "changed during validation")
    path = d.local(order, "shot.mp4")
    if not path.exists():
        with path.open("xb") as dest:
            dest.write(raw)
    d.need(d.sha(path) == expected, "preserve prior download")
    if not d.local(order, "result.json").exists():
        d.write(order/"result.json", request=key, state="ready")
    d.write(order/"receipt.json", request=key, file=path.name, sha256=expected, media=meta,
            state="received", performance="unreviewed", publication=False)
    return stored(order, key)


def receive(root, sid, source, expected, key):
    order, p = record(root, sid)
    d.need(p["provider"] == "flow" and p["request"] == key, "check ticket")
    previous = stored(order, key)
    if previous:
        d.need(previous.get("sha256") == expected, "different download")
        return previous
    return save(order, p, source, expected)


def flow_failed(root, sid, key):
    order, p = record(root, sid)
    d.need(p["provider"] == "flow" and p["request"] == key
           and not d.local(order, "shot.mp4").exists(), "check original ticket")
    d.write(order/"result.json", request=key, state="failed", reason="confirmed_web_failure")
    return dict(state="failed", shot=sid)


def collect(root, sid):
    order, p = record(root, sid)
    if p.get("pool") == w.POOL:
        return w.collect(root, sid)
    d.need(p["provider"] in ("flow", "kaggle"), "use original command")
    key = p["request"]
    previous = stored(order, key)
    if previous:
        return previous
    if p["provider"] == "flow":
        return dict(state="web_handoff", request=key, dispatch=False)
    user, slug = owner(), p["slug"]
    d.need(router.digest(user) == p["identity"] and re.fullmatch("avd-[a-f0-9]{24}", slug),
           "check account and job")
    job = f"{user}/{slug}/1"
    result = cli("kernels", "status", job)
    match = re.search(r'has status "(?:KernelWorkerStatus\.)?([A-Z_]+)"', result)
    status = match[1] if match else "UNKNOWN"
    if status in ("ERROR", "CANCEL_ACKNOWLEDGED"):
        d.write(order/"result.json", request=key, state="failed", reason=status)
        return dict(state="failed")
    if status in ("RUNNING", "QUEUED"):
        return dict(state=status.lower())
    if status != "COMPLETE":
        return dict(state="reconcile")
    with TemporaryDirectory() as tmp:
        name = slug + ".mp4"
        cli("kernels", "output", job, "-p", tmp, "--file-pattern", "^" + re.escape(name) + "$")
        source = d.local(Path(tmp), name)
        return save(order, p, source, d.sha(source))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--preview", metavar="SHOT")
    group.add_argument("--send", nargs=2, metavar=("SHOT", "REQUEST"))
    group.add_argument("--collect", metavar="SHOT")
    group.add_argument("--flow-ticket", nargs=4, metavar=("SHOT", "REQUEST", "DAILY_LEFT", "PRICE"))
    group.add_argument("--flow-receive", nargs=4, metavar=("SHOT", "REQUEST", "MP4", "SHA256"))
    group.add_argument("--flow-failed", nargs=2, metavar=("SHOT", "REQUEST"))
    args = parser.parse_args()
    if args.preview:
        return prepare(args.root, args.preview)
    if args.send:
        return start(args.root, *args.send)
    if args.collect:
        return collect(args.root, args.collect)
    if args.flow_ticket:
        sid, key, left, price = args.flow_ticket
        return ticket(args.root, sid, key, int(left), int(price))
    if args.flow_receive:
        sid, key, path, digest = args.flow_receive
        return receive(args.root, sid, Path(path), digest.lower(), key)
    if args.flow_failed:
        return flow_failed(args.root, *args.flow_failed)
    return plan(args.root, args.check)


if __name__ == "__main__":
    try:
        outcome = main()
    except Exception as exc:
        outcome = dict(state="blocked", error=type(exc).__name__, next="scan_before_any_submission")
    print(json.dumps(outcome, ensure_ascii=False))
    raise SystemExit(2 if outcome.get("state") in ("failed", "blocked", "reconcile") else 0)
