"""No network or credentials: exercise real reservations with simulated service boundaries."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import director as d, media
from scripts.daily import channels as c, dispatch as q

w = c.w
BOTH = ["hf", "kaggle"]


class Dispatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"movie"
        d.init(self.root, "demo", example=True)
        seed = d.read(self.root, "shots.json")["shots"][0]
        self.nodes = [dict(seed, model="auto-free", shot_id=s, scene_id=s) for s in ("A", "B")]
        self.save()
        self.now = 0
        self.enterContext(patch.object(q, "clock", side_effect=lambda: self.now))
        self.enterContext(patch.object(q, "sleep", side_effect=self.sleep))
        self.account = self.enterContext(patch.object(w, "account", return_value=self.free(50)))
        self.probe = self.enterContext(patch.object(w.z, "probe", return_value={"reservation_s": 50}))
        self.send = self.enterContext(patch.object(w.z, "submit", return_value="a"*32))
        self.enterContext(patch.object(w, "open_space", side_effect=AssertionError("network")))
        self.enterContext(patch.object(c, "owner", return_value="tester"))
        self.gpu = self.enterContext(patch.object(c, "gpu", return_value={"state": "available"}))
        self.push = self.enterContext(patch.object(c, "cli", side_effect=self.fake))
        self.enterContext(patch.object(w.z, "status", side_effect=TimeoutError))

    def free(self, n):
        return ("identity", {"remaining_s": n}, "mock")

    def sleep(self, delay):
        self.now += delay

    def save(self):
        (self.root/"shots.json").write_text(json.dumps(dict(schema_version=1, shots=self.nodes)))

    def fake(self, *args):
        if args[1] == "push":
            slug = json.loads((Path(args[3])/"kernel-metadata.json").read_text())["id"]
            return "Kernel version 1 successfully pushed. https://www.kaggle.com/code/" + slug
        if args[1] == "status":
            return 'job has status "KernelWorkerStatus.ERROR"'
        raise AssertionError(args)

    def run_batch(self, ids=("A", "B"), allow=BOTH, flex=(), **kw):
        batch = q.preview(self.root, ids, allow, flex)
        return q.run(self.root, ids, allow, flex, batch["key"], **kw)

    def test_insufficient_routes_other_and_suppresses_repeat(self):
        self.account.return_value = self.free(49)
        out = self.run_batch()
        self.assertEqual(out["closed"]["hf"], "insufficient")
        self.assertEqual(self.account.call_count, 1)
        self.assertEqual(c.record(self.root, "A")[1]["provider"], "kaggle")
        self.assertEqual(c.record(self.root, "B")[1]["provider"], "kaggle")
        self.send.assert_not_called()
        count = self.push.call_count
        self.run_batch()
        self.assertEqual(count, self.push.call_count)

    def test_bounded_backoff(self):
        self.probe.side_effect = TimeoutError
        self.gpu.side_effect = ConnectionError
        out = self.run_batch()
        self.assertEqual(self.probe.call_count, 5)
        self.assertEqual(self.gpu.call_count, 5)
        self.assertEqual(set(out["closed"]), set(BOTH))
        self.assertEqual(self.now, 30)
        self.assertFalse((self.root/".local").exists())

    def test_unknown_never_resends_or_blocks_independent_scene(self):
        self.send.side_effect = TimeoutError
        self.run_batch()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(c.record(self.root, "A")[1]["provider"], "wan")
        self.assertEqual(c.record(self.root, "B")[1]["provider"], "kaggle")
        self.run_batch()
        self.assertEqual(self.send.call_count, 1)

    def test_pinned_legacy_scene_and_explicit_flex(self):
        for node in self.nodes:
            node["model"] = w.z.WAN.model
        self.save()
        self.account.return_value = self.free(0)
        self.run_batch(flex=["B"])
        self.assertFalse(w.slot(self.root, "A").exists())
        self.assertEqual(c.record(self.root, "B")[1]["provider"], "kaggle")
        self.assertEqual(d.read(self.root, "shots.json")["shots"], self.nodes)

    def test_same_scene_and_scope(self):
        self.nodes[1].update(scene_id="A", entry=self.nodes[0]["exit"])
        self.save()
        self.run_batch(allow=["hf"])
        self.assertEqual(self.send.call_count, 1)
        self.gpu.assert_not_called()
        self.assertFalse(w.slot(self.root, "B").exists())

    def test_expired_and_changed_plans(self):
        batch = q.preview(self.root, ["A"], BOTH, [])
        self.nodes[0]["public_prompt"] += " changed"
        self.save()
        with self.assertRaises(ValueError):
            q.run(self.root, ["A"], BOTH, [], batch["key"])
        self.probe.assert_not_called()
        self.push.assert_not_called()

    def test_poll_cap_and_recovery(self):
        with patch.object(c, "collect", return_value={"state": "running"}) as read:
            out = self.run_batch(["A"], ["kaggle"])
            self.assertEqual(read.call_count, q.POLLS)
            self.assertEqual(out["results"]["A"]["state"], "reconcile")
        self.run_batch(["A"], ["kaggle"])
        self.assertEqual(sum(a.args[1] == "push" for a in self.push.call_args_list), 1)
        self.assertEqual(c.collect(self.root, "A")["state"], "failed")

    def test_deadline(self):
        self.probe.side_effect = TimeoutError
        out = self.run_batch(seconds=2)
        self.assertEqual(out["state"], "deadline")
        self.assertLessEqual(self.now, 2)
        self.push.assert_not_called()

    def test_end_to_end_split_and_resume(self):
        path = self.root.parent/"clip.mp4"
        media.ff(["-f", "lavfi", "-i", "color=size=832x480:rate=16", "-frames:v", "81",
                  "-c:v", "libx264", "-pix_fmt", "yuv420p", path])

        def cli(*args):
            if args[1] == "status":
                return 'job has status "KernelWorkerStatus.COMPLETE"'
            if args[1] == "output":
                name = args[2].split("/")[1] + ".mp4"
                (Path(args[4])/name).write_bytes(path.read_bytes())
                return ""
            return self.fake(*args)

        self.push.side_effect = cli
        self.account.side_effect = [self.free(50), self.free(0)]
        url = w.HOST + "/gradio_api/file=/tmp/test.mp4"
        with patch.object(w.z, "status", return_value=dict(state="ready", url=url)), \
                patch.object(w, "open_space", return_value=io.BytesIO(path.read_bytes())):
            out = self.run_batch()
        self.assertEqual(out["state"], "review")
        self.assertEqual(out["results"]["A"]["provider"], "hf")
        self.assertEqual(out["results"]["B"]["provider"], "kaggle")
        for sid in ("A", "B"):
            self.assertEqual(out["results"][sid]["sha256"], d.sha(path))
            self.assertEqual(out["results"][sid]["state"], "received")
        self.assertEqual(self.run_batch()["state"], "no_work")
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(sum(a.args[1] == "push" for a in self.push.call_args_list), 1)

    def test_recovers_before_limit_and_preserves_scope(self):
        self.probe.side_effect = [TimeoutError, ConnectionError, {"reservation_s": 50}]
        self.run_batch(["A"], ["hf"])
        self.assertEqual(self.probe.call_count, 3)
        self.assertEqual(self.send.call_count, 1)
        self.gpu.assert_not_called()

    def test_scene_and_provider_boundaries(self):
        self.nodes[0].update(model=w.z.WAN.model, model_locked=True)
        self.nodes[1].update(model=c.FLOW)
        self.save()
        batch = q.preview(self.root, ["A", "B"], BOTH, ["A"])
        self.assertFalse(batch["jobs"])
        self.assertFalse(self.run_batch(allow=["kaggle"])["results"])
        with self.assertRaises(ValueError):
            q.preview(self.root, ["A"], ["flow"], [])
        self.account.assert_not_called()
        self.push.assert_not_called()

    def test_changed_during_preflight(self):
        def edit(model):
            self.assertEqual(model, w.z.WAN)
            self.nodes[0].update(public_prompt="new line")
            self.save()
            return dict(reservation_s=50)
        self.probe.side_effect = edit
        self.assertEqual(self.run_batch()["state"], "changed")
        self.send.assert_not_called()
        self.push.assert_not_called()

    def test_rounds_stop_after_repeated_remote_failures(self):
        self.nodes = [dict(self.nodes[0], shot_id=s, scene_id=s) for s in "ABCDE"]
        self.save()
        out = self.run_batch(list("ABCDE"), ["kaggle"])
        self.assertEqual(out["closed"]["kaggle"], "repeated_failure")
        self.assertEqual(out["remaining"], ["D", "E"])
        self.assertEqual(sum(a.args[1] == "push" for a in self.push.call_args_list), 3)

    def test_no_send_after_deadline_or_invalid_scope(self):
        def late(model):
            self.now += 9
            return {"reservation_s": 50}
        self.probe.side_effect = late
        out = self.run_batch(seconds=8)
        self.assertEqual(out["state"], "deadline")
        self.send.assert_not_called()
        self.push.assert_not_called()
        key = q.preview(self.root, ["A"], ["hf"], [])["key"]
        with self.assertRaises(ValueError):
            q.run(self.root, ["A"], BOTH, [], key)
