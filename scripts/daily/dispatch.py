"""One bounded production pass. Offline by default; never retries a reserved submission."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic as clock, sleep
import urllib.error

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import director as d, router, shot
from scripts.daily import channels as c, wan as w

MODELS = {"hf": w.z.WAN.model, "kaggle": c.KG}
ATTEMPTS = 5
POLLS = 60
SECONDS = 7200
MAX_SHOTS = 128


def provider(p):
    if p.get("pool") == w.POOL:
        return "hf"
    if p.get("provider") == "kaggle":
        return "kaggle"
    return "original_entry"


def candidate(root, sid, fingerprint, allow, flex, ledger_root=None):
    project, node = shot.planned(root, sid)
    preferred = c.MODELS.get(node["model"])
    unlocked = node["model"] == "auto-free"
    d.need(unlocked or preferred in MODELS, "unsupported")
    options = list(allow) if unlocked or flex else [preferred] if preferred in allow else []
    if unlocked or flex:
        scene = [n for n in d.read(root, "shots.json")["shots"] if n["scene_id"] == node["scene_id"]]
        d.need(not any(n.get("asset") or n.get("request_project") or n.get("request_shot")
                       or n.get("model_locked") or n["review"] != "planned"
                       or w.slot(ledger_root or root, n["shot_id"]).parent.exists() for n in scene),
               "scene is not unbound")
    offers = []
    for name in options:
        spec = shot.proposal(project, node, w.z.WAN.model) if name == "hf" else None
        offers.append(c.proposal(node, MODELS[name], fingerprint, spec))
    return offers


def preview(root, ids, allow, flex, *, ledger_root=None):
    d.need(1 <= len(ids) <= MAX_SHOTS and len(set(ids)) == len(ids)
           and set(flex) <= set(ids) and allow and len(set(allow)) == len(allow)
           and set(allow) <= MODELS.keys(), "scope")
    ledger_root = ledger_root or root
    report = w.scan(root, all_models=True, independent=True, ledger_root=ledger_root)
    fp = report["fingerprint"]
    holds = dict(report["holds"])
    known = {n["shot_id"] for n in d.read(root, "shots.json")["shots"]}
    d.need(set(ids) <= known, "unknown shot")
    jobs, recover, closed = {}, {}, {}
    for sid, cause in list(holds.items()):
        if cause != "reconcile":
            continue
        _, record = c.record(ledger_root, sid)
        name = provider(record)
        if name in allow and sid in ids:
            recover[sid] = dict(provider=name, request=record["request"])
            del holds[sid]
        elif name in allow:
            closed[name] = "pending_outside_scope"
    for sid in ids:
        if sid not in report["eligible"]:
            continue
        try:
            offers = candidate(root, sid, fp, allow, sid in flex, ledger_root)
        except ValueError:
            holds[sid] = "verify_scene_or_prompt"
            continue
        if offers:
            jobs[sid] = offers
        else:
            holds[sid] = "channel_not_allowed"
    scope = dict(fingerprint=fp, allow=list(allow), shots=list(ids), flex=list(flex),
                 jobs=jobs, recover=recover, closed=closed)
    return dict(**scope, key=router.digest(scope), holds=holds, review_files=report["review_files"],
                dispatch=False)


class Deadline(Exception):
    pass


class Changed(Exception):
    pass


def temporary(exc):
    status = getattr(exc, "code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None:
        return status in (408, 500, 502, 503, 504)
    return isinstance(exc, (ConnectionError, TimeoutError, urllib.error.URLError,
                            subprocess.TimeoutExpired, subprocess.CalledProcessError)) or (
        type(exc).__module__.startswith("httpx") and type(exc).__name__ in
        ("ConnectError", "ReadError", "ReadTimeout", "ConnectTimeout", "RemoteProtocolError"))


def issue(root, offer, verify):
    if offer["provider"] == "kaggle":
        def claim(root, p, **extra):
            verify(extra["identity"])
            return c.reserve_slot(root, p, **extra)
        return c.push(root, offer, claim=claim)
    identity, info, auth = w.account()
    if info["remaining_s"] < w.COST:
        raise c.Insufficient()
    service = w.z.probe(w.z.WAN)
    verify(identity)
    return w.place(root, offer["preview"], service, identity, info, auth)


def run(root, ids, allow, flex, key, *, seconds=SECONDS, ledger_root=None, before=None, check=None):
    d.need(type(seconds) is int and 1 <= seconds <= SECONDS, "invalid deadline")
    end = clock() + seconds
    ledger_root = ledger_root or root
    batch = preview(root, ids, allow, flex, ledger_root=ledger_root)
    d.need(batch["key"] == key, "review current scope")
    jobs = batch["jobs"].copy()
    closed = batch["closed"].copy()
    pending = {sid: row["provider"] for sid, row in batch["recover"].items()}
    polls = {sid: 0 for sid in ids}
    results, events = {}, []
    failures = dict.fromkeys(allow, 0)

    def guard():
        if check:
            check()
        if clock() >= end:
            raise Deadline

    def pause(delay):
        guard()
        sleep(min(delay, max(0, end - clock())))
        guard()

    def verify(p, identity):
        sid = p["shot"]
        report = w.scan(root, all_models=True, independent=True, ledger_root=ledger_root)
        if (report["fingerprint"] != batch["fingerprint"] or sid not in report["eligible"]
                or p not in candidate(root, sid, report["fingerprint"], allow, sid in flex, ledger_root)):
            raise Changed
        guard()
        if before:
            before(p, identity)
            guard()

    def attempt(sid, name, offer=None):
        for index in range(ATTEMPTS):
            guard()
            try:
                if offer is None:
                    _, record = c.record(ledger_root, sid)
                    if provider(record) != name or (sid in batch["recover"] and
                            record["request"] != batch["recover"][sid]["request"]):
                        raise Changed
                    return c.collect(ledger_root, sid)
                return issue(ledger_root, offer, lambda identity: verify(offer, identity))
            except (Changed, Deadline):
                raise
            except c.Insufficient:
                return dict(state="insufficient")
            except Exception as exc:
                # Never infer a missing remote job from a timeout, error or empty response.
                if offer is not None and w.slot(ledger_root, sid).exists():
                    return dict(state="reconcile")
                events.append(dict(shot=sid, provider=name, attempt=index+1, error=type(exc).__name__))
                if not temporary(exc) or index == ATTEMPTS-1:
                    return dict(state="unavailable")
                pause(2**index)

    def finish(sid, name, out):
        state = out["state"]
        if state in ("submitted", "queued", "running", "reconcile"):
            limit = ATTEMPTS if state == "reconcile" else POLLS
            if polls[sid] < limit:
                pending[sid] = name
                return
        pending.pop(sid, None)
        if state == "received":
            failures[name] = 0
        elif state == "failed":
            failures[name] += 1
            if out.get("reason") in ("quota", "rate limit", "sign in") or failures[name] >= 3:
                closed[name] = out.get("reason", "repeated_failure")
        else:
            closed[name] = "unresolved"
            out = dict(state="reconcile")
        results[sid] = dict(out, provider=name, model=MODELS[name])

    def process():
        # A sweep must retire a job, consume a finite poll or exit. No outer restart.
        for _ in range((POLLS+2) * len(ids) + 1):
            guard()
            for sid, name in list(pending.items()):
                polls[sid] += 1
                finish(sid, name, attempt(sid, name))
            for sid, offers in list(jobs.items()):
                guard()
                for p in offers:
                    name = p["provider"]
                    if name in closed or name in pending.values():
                        continue
                    out = attempt(sid, name, p)
                    if out["state"] in ("insufficient", "unavailable"):
                        closed[name] = out["state"]
                        continue
                    del jobs[sid]
                    finish(sid, name, out)
                    break
            if not pending:
                return "partial" if jobs or any(r["state"] != "received" for r in results.values()) else (
                    "review" if results else "no_work")
            if any(polls[s] for s in pending):
                pause(60 if any(n == "kaggle" for n in pending.values()) else 5)
        return "round_limit"

    try:
        state = process()
    except Deadline:
        state = "deadline"
    except Changed:
        state = "changed"
    return dict(state=state, results=results, remaining=list(jobs), pending=pending,
                closed=closed, holds=batch["holds"], polls=polls, errors=events)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root", type=Path)
    parser.add_argument("--shots", nargs="+")
    parser.add_argument("--allow", nargs="+", choices=list(MODELS))
    parser.add_argument("--flex", nargs="+", default=[])
    parser.add_argument("--seconds", type=int, default=SECONDS)
    parser.add_argument("--execute", metavar="PREVIEW_KEY")
    args = parser.parse_args()
    if not args.shots and not args.allow and not args.execute and not args.flex:
        return dict(**w.scan(args.root, all_models=True, independent=True), dispatch=False)
    d.need(args.shots and args.allow, "explicit scope required")
    scope = (args.root, args.shots, args.allow, args.flex)
    if args.execute is None:
        return preview(*scope)
    return run(*scope, args.execute, seconds=args.seconds)


if __name__ == "__main__":
    try:
        outcome = main()
    except Exception as exc:
        outcome = dict(state="blocked", error=type(exc).__name__, next="rescan")
    print(json.dumps(outcome, ensure_ascii=False))
    raise SystemExit(2 if outcome.get("state") in ("blocked", "changed", "deadline", "partial", "round_limit") else 0)
