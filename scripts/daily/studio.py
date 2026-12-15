"""Opt-in production of an internal cut. Default invocation is read-only."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import sys
from time import time as now

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import director as d, media, router, shot
from scripts.daily import channels as c, dispatch as q, screening, wan as w

DAY = 86400
MAX_IDLE = 3
FINAL = {"candidate", "stopped", "expired", "blocked", "limit"}


def take(sid, n):
    return sid if not n else "take_" + router.digest([sid, n])[:32]


def preview(root, ids, allow, days, rights, run_id="initial"):
    d.need(d.ID.fullmatch(run_id), "invalid run id")
    d.need(not root.is_symlink() and not root.is_junction()
           and not root.resolve().is_relative_to(w.SKILL), "external project required")
    p = d.brief(root)
    report = d.plan(root)
    nodes = d.read(root, "shots.json")["shots"]
    index = {node["shot_id"]: node for node in nodes}
    d.need(0 < len(ids) <= q.MAX_SHOTS and len(ids) == len(set(ids))
           and set(ids) <= index.keys() and len(set(allow)) == len(allow)
           and set(allow) <= q.MODELS.keys() and type(days) is int and 1 <= days <= 14
           and rights in ("owned", "licensed") and p["brief"]["timeline_owner"] == "director"
           and report["route"] != "needs_revision" and not report.get("joins_to_check")
           and report["fingerprint"] == router.digest([p, nodes]), "invalid production scope")
    if p["brief"].get("track"):
        d.asset(root, p["brief"]["track"])
    prompts = {}
    for sid in ids:
        n = index[sid]
        if "local_design" in n or n.get("asset") or n.get("request_project") or n.get("request_shot"):
            continue
        variants = n.get("public_variants", [])
        d.need(isinstance(variants, list) and len(variants) <= 2, "at most two retakes")
        choices = [n.get("public_prompt"), *variants]
        for text in choices:
            d.need(isinstance(text, str) and 1 <= len(text.strip()) <= 1800
                   and text.isprintable() and not re.search(
                       r"(?i)(?:https?:|file:|[/\\]|@|bearer\s|api[_ -]?key|(?:sk-|hf_)\w{8})", text),
                   "review public text")
        d.need(len({v.strip().casefold() for v in choices}) == len(choices)
               and not any(take(sid, i) in index for i in range(1, len(choices))),
               "duplicate take")
        prompts[sid] = choices
    modules = (d, media, q, c, w, w.z, shot, c.nb, screening, router)
    code = [d.sha(Path(m.__file__)) for m in modules] + [d.sha(Path(__file__))]
    scope = dict(shots=list(ids), allow=list(allow), days=days, rights=rights, run_id=run_id)
    spec = dict(scope=scope, project=report["fingerprint"], implementation=router.digest(code),
                root=router.digest(str(root.resolve())), models={a:q.MODELS[a] for a in allow},
                prompts=prompts, max_orders=sum(map(len, prompts.values())) if allow else 0,
                cash=0, dispatch=False)
    return dict(**spec, key=router.digest(spec))


def replace(path, data):
    tmp = d.local(path.parent, path.name+"."+secrets.token_hex(6)+".new")
    with tmp.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, allow_nan=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@contextmanager
def exclusive(base):
    # A process crash releases the OS lock; never remove or reset a reservation.
    with d.local(base, "studio.lock").open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def init_work(root, folder):
    work = d.local(folder, "work")
    work.mkdir(exist_ok=True)
    project = d.brief(root)
    path = d.local(work, "project.json")
    if not path.exists():
        d.write(path, **{k:v for k,v in project.items() if k != "schema_version"})
    d.need(d.read(work, "project.json") == project, "work brief changed")
    for ref in [*project["references"], project["brief"].get("track")]:
        if ref:
            d.need(d.ingest(work, d.asset(root, ref), ref["rights"])["path"] == ref["path"],
                   "noncanonical reference")
    return work


def project_view(root, folder, work, spec, state):
    """Reconstruct selections from the source and real receipts, never from a task status."""
    nodes = d.read(root, "shots.json")["shots"]
    states, files = w.ledger(root)
    scope = spec["scope"]
    reviews, ids, pins, reasons = [], [], {}, {}
    waiting = set()
    previous = {}
    for node in nodes:
        sid, scene = node["shot_id"], node["scene_id"]
        asset = node.get("asset")
        if asset:
            path = d.asset(root, asset)
            d.need(d.ingest(work, path, asset["rights"]) == asset, "noncanonical asset")
        selected = (asset and node["review"] == "selected"
                    and node.get("selection") == d.selection_key(node)
                    and isinstance(node.get("evidence"), str) and node["evidence"].strip())
        if not selected and sid in scope["shots"] and scene not in waiting:
            choices = spec["prompts"].get(sid, [])
            for number in range(max(1, len(choices))):
                tid = take(sid, number)
                if choices:
                    node.update(shot_id=tid, public_prompt=choices[number])
                elif not asset:
                    reasons[sid] = "create_local" if "local_design" in node else "linked_order"
                    break
                status = states.get(router.digest(tid))
                if not asset and status not in ("review", "failed"):
                    ids.append(tid)
                    break
                if not asset:
                    if status == "failed":
                        reasons[sid] = "failed_order"
                        break
                    _, record = c.record(root, tid)
                    model = record["model"]
                    channel = q.provider(record)
                    if (channel not in scope["allow"] or model != q.MODELS[channel]
                            or node["model"] not in ("auto-free", model)
                            or pins.get(scene, model) != model):
                        reasons[sid] = "verify_original_model"
                        break
                    if channel == "hf":
                        req = shot.proposal(d.brief(root), node, model)["request"]
                        expected = router.digest([w.POOL, req])
                    else:
                        expected = state["claims"].get(tid) or c.proposal(
                            node, model, spec["project"])["request"]
                    if record["request"] != expected:
                        reasons[sid] = "verify_original_request"
                        break
                    pins[scene] = model
                    path = Path(files[router.digest(tid)])
                    node["model"] = model
                decision = state["decisions"].get(tid)
                context = router.digest([d.sha(path), node, previous.get(scene)])
                if not decision:
                    view = screening.inspect(folder, path, node, previous.get(scene))
                    if "local_design" in node:
                        view["local_design"] = node["local_design"]
                    reviews.append(dict(**view, shot=sid, take=tid, number=number,
                                        context=context,
                                        motion_required=node.get("motion_required") is True))
                    break
                d.need(decision["context"] == context, "review context changed")
                if decision["verdict"] == "accept":
                    node.update(asset=asset or d.ingest(work, path, scope["rights"]),
                                review="selected", evidence=decision["evidence"], shot_id=sid)
                    node["selection"] = d.selection_key(node)
                    selected = True
                    break
                if number+1 >= len(choices):
                    reasons[sid] = "no_more_takes"
                    break
        if selected:
            previous[scene] = dict(shot=sid, file=str(d.asset(work, node["asset"])),
                                   selection=node["selection"], start=node.get("start", 0),
                                   stop=node.get("stop"), exit=node["exit"])
        else:
            waiting.add(scene)
    for node in nodes:
        if node["scene_id"] in pins:
            node["model"] = pins[node["scene_id"]]
    path = d.local(work, "shots.json")
    data = dict(schema_version=1, shots=nodes)
    if path.exists():
        old = d.read(work, "shots.json")
        d.need(old == data or router.digest(old) == state.get("view"), "edited work copy")
    replace(path, data)
    state["view"] = router.digest(data)
    priority = {take(sid, i): rank for rank, sid in enumerate(scope["shots"]) for i in range(3)}
    return sorted(ids, key=priority.get), reviews, reasons


def drive(root, folder, spec, state, decision, save):
    work = init_work(root, folder)
    scope = spec["scope"]
    allow = scope["allow"]
    limit = 3*len(scope["shots"])
    window = int(now() // DAY)
    if window > state["day"]:
        state.update(day=window, seconds=q.SECONDS, closed={})
    if state.get("next_utc", 0) > now() and not decision:
        return dict(state="waiting", next_utc=state["next_utc"], closed=state["closed"])
    state.pop("next_utc", None)
    prior = router.digest([state["decisions"], w.ledger(root)[0]])
    last = {}

    def guard():
        if now() >= state["until"] or d.local(folder, "STOP").exists() or (
                router.digest([d.read(root, "project.json"), d.read(root, "shots.json")["shots"]])
                != spec["project"]):
            raise q.Changed

    def bind(offer, identity):
        guard()
        name = offer["provider"]
        texts = {take(sid, i): text for sid, options in spec["prompts"].items()
                 for i, text in enumerate(options)}
        if (name not in allow or texts.get(offer["shot"]) != offer["public_prompt"]
                or router.digest(d.read(work, "shots.json")) != state["view"]
                or d.read(work, "project.json") != d.read(root, "project.json")):
            raise q.Changed
        if state["identities"].setdefault(name, identity) != identity:
            raise q.Changed
        state["claims"][offer["shot"]] = offer["request"]
        save()

    for _ in range(2*limit+2):
        guard()
        ids, reviews, issues = project_view(root, folder, work, spec, state)
        save()
        if decision:
            token, verdict, note = decision
            d.need(verdict in ("accept", "reject") and isinstance(note, str)
                   and 12 <= len(note.strip()) <= 1200
                   and any(r["token"] == token for r in reviews), "stale or incomplete screening")
        for r in reviews:
            if r["motion_required"] and r["still"]:
                verdict, note = "reject", "Motion required; all decoded full frames identical."
            elif decision and r["token"] == decision[0]:
                _, verdict, note = decision
            else:
                continue
            state["decisions"][r["take"]] = dict(token=r["token"], verdict=verdict,
                                                  context=r["context"], evidence=note, sha256=r["sha256"])
        if decision or any(r["take"] in state["decisions"] for r in reviews):
            decision = None
            state["idle"] = 0
            save()
            continue
        report = d.plan(work)
        if report.get("strategy"):
            guard()
            built = d.build(work)
            path = d.local(work, built["path"])
            media.audit(path, d.brief(work)["brief"])
            guard()
            return dict(state="candidate", file=str(path), sha256=built["sha256"],
                        pending=list(d.CHECKS), approved=False)

        active = [name for name in allow if name not in state["closed"]]
        duration = min(state["seconds"], int(state["until"]-now()))
        if not ids or not allow:
            break
        if not active or duration <= 0:
            last = {"state": "partial"}
            break
        batch = q.preview(work, ids, active, [], ledger_root=root)
        issues.update({k:v for k,v in batch["holds"].items() if k in ids})
        if not batch["jobs"] and not batch["recover"]:
            if state["closed"]:
                last = {"state": "partial"}
            break
        state["runs"] += 1
        if state["runs"] > 2*limit + scope["days"]:
            return dict(state="limit")
        save()
        started = q.clock()
        last = q.run(work, ids, active, [], batch["key"], seconds=duration,
                     ledger_root=root, before=bind, check=guard)
        state["seconds"] -= max(1, int(q.clock()-started)+1)
        state["closed"].update(last["closed"])
        save()
        if last["state"] in ("changed", "round_limit"):
            return dict(state="blocked", reason=last["state"])
        if not any(r["state"] in ("received", "failed") for r in last["results"].values()):
            break
    else:
        return dict(state="limit")


    if reviews:
        return dict(state="screen", reviews=reviews, holds=issues, closed=state["closed"])
    details = dict(holds=issues, closed=state["closed"], pending=report.get("pending", []),
                   route=report["route"])
    if last.get("state") in ("partial", "deadline"):
        progress = prior != router.digest([state["decisions"], w.ledger(root)[0]])
        state["idle"] = 0 if progress else state["idle"]+1
        due = int(now()) + DAY
        if state["idle"] < MAX_IDLE and due < state["until"]:
            state["next_utc"] = due
            return dict(state="waiting", next_utc=due, **details)
    return dict(state="blocked", **details)


def advance(root, key, *, start=None, decision=None, stop=False):
    d.need(re.fullmatch("[0-9a-f]{64}", key) and not root.is_symlink()
           and not root.is_junction() and not root.resolve().is_relative_to(w.SKILL), "invalid task")
    base = d.local(root, ".local")
    folder = d.local(root, ".local/studio/"+key)
    path = d.local(folder, "state.json")
    if stop:
        d.need(path.is_file(), "unknown task")
        d.local(folder, "STOP").touch(exist_ok=True)
        return dict(state="stopped")
    if start:
        sc = start["scope"]
        d.need(start == preview(root, sc["shots"], sc["allow"], sc["days"], sc["rights"], sc["run_id"])
               and start["key"] == key, "changed preview")
        base.mkdir(exist_ok=True)
    with exclusive(base):
        if start:
            folder.mkdir(parents=True, exist_ok=False)
            timestamp = int(now())
            d.write(path, scope=sc, until=timestamp+sc["days"]*DAY, day=timestamp//DAY,
                    seconds=q.SECONDS, closed={}, runs=0, idle=0, claims={}, identities={}, decisions={})
        state = d.read(folder, "state.json")
        if d.local(folder, "STOP").exists():
            return dict(state="stopped")
        sc = state["scope"]
        spec = preview(root, sc["shots"], sc["allow"], sc["days"], sc["rights"], sc["run_id"])
        d.need(spec["key"] == key, "changed source or implementation")
        if "final" in state:
            final = state["final"]
            if final["state"] == "candidate":
                work = d.local(folder, "work")
                built = d.candidate(work, d.plan(work))
                d.need(built["sha256"] == final["sha256"], "changed candidate")
            return final
        if now() >= state["until"]:
            return dict(state="expired")
        result = drive(root, folder, spec, state, decision, lambda: replace(path, state))
        if result["state"] in FINAL:
            state["final"] = result
        replace(path, state)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root", type=Path)
    parser.add_argument("--shots", nargs="+")
    parser.add_argument("--allow", nargs="+", choices=list(q.MODELS), default=[])
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--run-id", default="initial")
    parser.add_argument("--rights", choices=("owned", "licensed"))
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--start")
    modes.add_argument("--resume")
    modes.add_argument("--stop")
    parser.add_argument("--judge", nargs=3, metavar=("TOKEN", "VERDICT", "EVIDENCE"))
    a = parser.parse_args()
    d.need(not a.judge or a.resume, "judge requires active task")
    if a.resume or a.stop:
        d.need(not (a.shots or a.rights or a.allow) and a.days == 1 and a.run_id == "initial", "immutable scope")
        return advance(a.root, a.resume or a.stop, decision=a.judge, stop=bool(a.stop))
    if not a.shots and not a.start and not a.allow and not a.rights:
        return w.scan(a.root, all_models=True, independent=True)
    spec = preview(a.root, a.shots, a.allow, a.days, a.rights, a.run_id)
    return advance(a.root, a.start, start=spec) if a.start else spec


if __name__ == "__main__":
    try:
        out = main()
    except Exception as exc:
        out = dict(state="blocked", error=type(exc).__name__, next="inspect_local_state")
    print(json.dumps(out, ensure_ascii=False))
    raise SystemExit(2 if out.get("state") in ("blocked", "limit", "expired") else 0)
