"""Offline quota rehearsal. The dispatcher has no live transport."""
import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


def digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


class Adapter(Protocol):
    def capabilities(self) -> dict: ...
    def quota(self) -> dict: ...
    def estimate(self, request: dict) -> int: ...
    def submit(self, key: str) -> str: ...
    def status(self, key: str) -> tuple: ...
    def fetch(self, job: str) -> dict: ...


@dataclass
class Mock:
    """Fixed grant ceiling for one immutable mock package; never a paid balance."""
    name: str
    units: int | None = None
    expires: int = 0
    hard_stop: bool = False
    external: bool = False
    fault: str | None = None
    model: str = "test:1"
    package: str = "trial"
    calls: int = 0
    orders: set = field(default_factory=set,init=False)

    def capabilities(self):
        return dict(model=self.model, modes=["i2v","t2v","reference","first_last"],
                    resolutions=["480p","720p","1080p"], seconds=15, sound=False,
                    region="lab", rights="licensed", storage="local", approved=True,
                    watermark=False, retired=False, external=self.external)

    def quota(self):
        return dict(grant=self.units, package=self.package, expires=self.expires,
                    hard_stop=self.hard_stop, verified=True, kind="free")

    def estimate(self, request):
        return request["seconds"] * (2 if request["resolution"] == "1080p" else 1)

    def submit(self, key):
        self.calls += 1
        self.orders.add(key)
        if self.fault == "timeout":
            raise TimeoutError()
        return "mock-" + key

    def status(self, key):
        if key not in self.orders or self.fault == "timeout":
            return "reconcile", None
        return ("failed" if self.fault == "failed" else "received"), "mock-" + key

    def fetch(self, job):
        return {"mock_receipt": job, "media": None}


def eligible(p, req, lock):
    cap, q = p.capabilities(), p.quota()
    if (p.name not in req["allow"] or cap["external"] or cap["storage"] != "local"
            or cap["watermark"] or cap["retired"] or not cap["approved"]
            or cap["rights"] != req["rights"] or cap["region"] != req["region"]
            or req["mode"] not in cap["modes"] or req["seconds"] > cap["seconds"]
            or req["resolution"] not in cap["resolutions"]
            or req["sound"] is not cap["sound"]
            or (lock and lock != (p.name, cap["model"]))):
        return False
    return (q["hard_stop"] is True and q["verified"] is True and q["kind"] == "free"
            and type(q["grant"]) is int and type(q["expires"]) is int
            and q["expires"] > time.time() + 60)


def begin(db):
    db.execute("BEGIN IMMEDIATE")
    db.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, scene TEXT, provider TEXT, model TEXT,
        package TEXT, units INTEGER, state TEXT, remote TEXT, shot TEXT)""")


def settle(db, p, key):
    state, remote = p.status(key)
    if state not in ("failed", "received"):
        return dict(state="reconcile", request=key, provider=p.name)
    # The simulated service only returns confirmed failures with zero usage.
    db.execute("""UPDATE jobs SET state=?, remote=? WHERE id=?
                  AND state IN ('requested','reconcile')""", (state, remote, key))
    db.commit()
    result = p.fetch(remote) if state == "received" else {}
    return dict(result, state=state, request=key, provider=p.name, cash=0)


def route(path, req, providers, simulate=False):
    """Request fingerprint excludes eligibility so a timeout can't fail over."""
    if (type(req["seconds"]) is not int or req["seconds"] <= 0
            or not isinstance(req["allow"], list) or req["external"] is not False
            or not isinstance(req["assets"], list)
            or (req["mode"] != "t2v" and not req["assets"])
            or any(not re.fullmatch("[0-9a-f]{64}", a) for a in req["assets"])
            or any(type(p) is not Mock or not re.fullmatch(r"[\w.:-]{1,48}", value)
                   for p in providers for value in (p.name, p.model, p.package))
            or len(set(p.name for p in providers)) != len(providers)):
        return {"state":"blocked", "reason":"invalid offline request"}
    key = digest({k:req[k] for k in ("project","scene","shot","version","assets",
                                      "prompt","seconds","mode","resolution","sound","region")})
    scene = digest([req["project"], req["scene"]])
    shot = digest([req["project"], req["shot"]])
    target = path if simulate or Path(path).exists() else ":memory:"
    with closing(sqlite3.connect(target, timeout=10)) as db:
        begin(db)
        prior = db.execute("SELECT state,provider,model,remote FROM jobs WHERE id=?",
                           (key,)).fetchone()
        if prior:
            state, name, model, remote = prior
            db.commit()
            if state in ("requested","reconcile"):
                for p in providers:
                    if simulate and (p.name,p.model)==(name,model) and not p.external:
                        return settle(db, p, key)
                state = "reconcile"
            return dict(state=state, request=key, provider=name, remote=remote, cached=True)
        unresolved = db.execute("""SELECT id,provider FROM jobs WHERE shot=?
                                   AND state IN ('requested','reconcile')""",(shot,)).fetchone()
        if unresolved:
            return dict(state="reconcile",request=unresolved[0],provider=unresolved[1])
        lock = db.execute("SELECT provider,model FROM jobs WHERE scene=? AND state!='failed'",
                          (scene,)).fetchone()
        for p in sorted(providers, key=lambda p: (p.expires or 0, p.name)):
            if not eligible(p, req, lock):
                continue
            units = p.estimate(req)
            used, = db.execute("""SELECT coalesce(sum(units),0) FROM jobs
                   WHERE provider=? AND package=? AND state!='failed'""",
                               (p.name,p.package)).fetchone()
            if used + units > p.units:
                continue
            if not simulate:
                return dict(state="dry_run", provider=p.name, units=units, cash=0)
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,'requested',NULL,?)",
                       (key,scene,p.name,p.model,p.package,units,shot))
            db.commit()
            try:
                remote = p.submit(key)
            except TimeoutError:
                db.execute("UPDATE jobs SET state='reconcile' WHERE id=? AND state='requested'",
                           (key,))
                db.commit()
                return dict(state="reconcile", request=key, provider=p.name)
            db.execute("UPDATE jobs SET remote=? WHERE id=?", (remote,key))
            db.commit()
            return settle(db, p, key)
        return dict(state="blocked", reason="no verified free match or scene locked")
