import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.router import Mock, route


class Routing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "jobs.db"
        self.req = dict(project="p", shot="a", scene="one", version="1",
                        assets=["a"*64], prompt="private words", mode="i2v",
                        seconds=5, resolution="720p", region="lab", sound=False,
                        allow=["one", "two"], rights="licensed", external=False)
        self.mock = Mock("one",units=5,expires=int(time.time())+86400,hard_stop=True)

    def run_job(self, **updates):
        return route(self.db, self.req | updates, [self.mock], simulate=True)

    def test_T06_unknown(self):
        self.mock.units = None
        self.assertEqual(self.run_job()["state"], "blocked")
        self.assertFalse(self.mock.calls)
        self.mock.units = 20
        self.mock.hard_stop = False
        self.assertEqual(self.run_job()["state"], "blocked")

    def test_T07_race(self):
        with ThreadPoolExecutor(2) as pool:
            jobs = list(pool.map(lambda name: self.run_job(shot=name), ["a", "b"]))
        self.assertCountEqual([j["state"] for j in jobs], ["blocked", "received"])
        self.assertEqual(self.mock.calls, 1)

    def test_T08_lost_ack_and_restart(self):
        self.mock.fault = "timeout"
        self.assertEqual(self.run_job()["state"], "reconcile")
        replacement = Mock("two",units=100,expires=self.mock.expires,hard_stop=True)
        result = route(self.db, self.req, [replacement], simulate=True)
        self.assertEqual(result["state"], "reconcile")
        self.assertFalse(replacement.calls)
        update = self.run_job(version="2", prompt="changed")
        self.assertEqual(update["state"], "reconcile")
        self.assertEqual(self.mock.calls, 1)
        self.mock.fault = None
        self.assertEqual(self.run_job()["state"], "received")
        self.assertEqual(self.run_job()["state"], "received")
        self.assertEqual(self.mock.calls, 1)
        self.assertNotIn(b"private words", self.db.read_bytes())

    def test_T09_lock(self):
        self.run_job()
        other = Mock("two",units=100,expires=self.mock.expires,hard_stop=True)
        result = route(self.db, self.req | {"shot":"b"}, [self.mock, other], simulate=True)
        self.assertEqual(result["state"], "blocked")
        self.assertFalse(other.calls)

    def test_T10_local_only(self):
        self.mock.external = True
        self.assertEqual(self.run_job()["state"], "blocked")
        self.assertFalse(self.mock.calls)

    def test_preview_and_expiry(self):
        soon = Mock("two",units=100,expires=int(time.time())+750,hard_stop=True)
        res = route(self.db, self.req, [self.mock, soon])
        self.assertEqual((res["state"],res["provider"]), ("dry_run","two"))
        self.assertFalse(self.db.exists())
        soon.expires = 2
        self.assertEqual(route(self.db,self.req,[soon])["state"], "blocked")

    def test_failure_and_retry(self):
        self.mock.fault = "failed"
        self.assertEqual(self.run_job()["state"], "failed")
        self.mock.fault = None
        self.assertEqual(self.run_job()["state"], "failed")
        self.assertEqual(self.run_job(version="2")["state"], "received")
        self.assertEqual(self.mock.calls, 2)

    def test_changed_package_and_model(self):
        self.run_job()
        self.mock.package = "new"
        self.mock.model = "test:2"
        self.assertEqual(self.run_job(shot="b")["state"],"blocked")
        self.mock.model = "test:1"
        self.assertEqual(self.run_job(shot="b")["state"],"received")

    def test_unknown_defaults(self):
        provider = Mock("unverified")
        self.assertEqual(route(self.db,self.req | {"allow":["unverified"]},
                               [provider])["state"],"blocked")
