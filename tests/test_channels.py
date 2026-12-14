import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.daily import channels as c
from scripts import director as d, media, shot


class Channels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "demo"
        d.init(self.root, "demo", example=True)
        self.node = d.read(self.root, "shots.json")["shots"][0]
        self.node.update(notes="never transmit this", public_prompt='A pinecone. "quoted"')
        self.model(c.KG)
        self.calls = []
        self.enterContext(patch.object(c, "cli", side_effect=self.fake))
        self.enterContext(patch.object(c.w, "account", side_effect=AssertionError("HF")))
        self.enterContext(patch.object(c.w.z, "probe", side_effect=AssertionError("network")))
        self.left = "30.00h"
        self.state = "RUNNING"

    def model(self, name):
        self.node["model"] = name
        (self.root/"shots.json").write_text(json.dumps(dict(schema_version=1, shots=[self.node])))

    def fake(self, *args):
        self.calls.append(args[:2])
        if args[0] == "quota":
            return f"resource,remaining,total\nGPU,{self.left},30.00h\n"
        if args[1] == "init":
            (Path(args[3])/"kernel-metadata.json").write_text('{"id":"tester/INSERT_KERNEL_SLUG_HERE"}')
            return ""
        if args[1] == "push":
            stage = Path(args[3])
            meta = json.loads((stage/"kernel-metadata.json").read_text())
            self.assertEqual(len(list(stage.iterdir())), 2)
            self.assertEqual(meta["is_private"], "true")
            self.assertEqual(meta["enable_gpu"], "true")
            self.assertEqual(meta["kernel_type"], "notebook")
            self.slug = meta["id"]
            raw = (stage/meta["code_file"]).read_text(encoding="utf8")
            self.assertNotIn("never transmit", raw)
            self.assertNotIn(str(self.root), raw)
            code = json.loads(raw)["cells"][0]["source"]
            compile(code, "notebook", "exec")
            self.assertIn(self.slug.split("/")[1] + ".mp4", code)
            return f"Kernel version 1 successfully pushed. Please check progress at https://www.kaggle.com/code/{self.slug}"
        self.assertEqual(args[2], self.slug + "/1")
        if args[1] == "status":
            return f'{args[2]} has status "KernelWorkerStatus.{self.state}"'
        if args[1] == "output":
            self.movie(Path(args[4])/(self.slug.split("/")[1] + ".mp4"))
            return ""
        raise AssertionError(args[0])

    def movie(self, path):
        media.ff(["-f", "lavfi", "-i", "color=size=832x480:rate=16", "-frames:v", "81",
                  "-c:v", "libx264", "-pix_fmt", "yuv420p", path])

    def test_offline_and_lock(self):
        self.model(c.w.z.WAN.model)
        self.assertEqual(c.plan(self.root)["routes"]["S01"], "hf")
        self.assertFalse(self.calls)
        self.model("auto-free")
        with patch.object(c, "hf", side_effect=TimeoutError):
            r = c.plan(self.root, online=True)
        self.assertEqual(r["routes"]["S01"], "pin:kaggle")
        with self.assertRaises(ValueError):
            c.prepare(self.root, "S01")

    def test_bind_and_budget(self):
        key = c.prepare(self.root, "S01")["request"]
        self.left = "0.01h"
        with self.assertRaises(ValueError):
            c.start(self.root, "S01", key)
        self.left = "30.00h"
        self.node["public_prompt"] += " changed"
        self.model(c.KG)
        with self.assertRaises(ValueError):
            c.start(self.root, "S01", key)
        self.assertFalse((self.root/".local").exists())

    def test_kaggle_roundtrip(self):
        key = c.prepare(self.root, "S01")["request"]
        self.assertEqual(c.start(self.root, "S01", key)["state"], "submitted")
        self.assertEqual(c.collect(self.root, "S01")["state"], "running")
        with self.assertRaises(ValueError):
            c.start(self.root, "S01", key)
        self.state = "COMPLETE"
        done = c.collect(self.root, "S01")
        self.assertEqual(done["state"], "received")
        self.assertEqual(d.sha(Path(done["file"])), done["sha256"])
        self.assertEqual(c.collect(self.root, "S01"), done)
        self.assertEqual(self.calls.count(("kernels", "push")), 1)
        self.assertEqual(self.calls.count(("kernels", "output")), 1)
        self.assertIn("S01", c.w.scan(self.root)["review_files"])
        self.assertEqual(shot.history(self.root, "S01")[1]["provider"], "kaggle")
        self.assertEqual(d.read(self.root, "shots.json")["shots"], [self.node])

    def test_flow_only_ticket_and_review(self):
        self.model(c.FLOW)
        key = c.prepare(self.root, "S01")["request"]
        with self.assertRaises(ValueError):
            c.start(self.root, "S01", key)
        with self.assertRaises(ValueError):
            c.ticket(self.root, "S01", key, 9, 10)
        ticket = c.ticket(self.root, "S01", key, 50, 10)
        self.assertEqual(ticket["state"], "web_handoff")
        source = self.root.parent/"download.mp4"
        self.movie(source)
        with self.assertRaises(ValueError):
            c.receive(self.root, "S01", source, "0"*64, key)
        with self.assertRaises(ValueError):
            c.receive(self.root, "S01", source, d.sha(source), key)
        source = self.root.parent/"correct.mp4"
        media.ff(["-f", "lavfi", "-i", "color=size=1280x720:rate=24", "-t", "6",
                  "-c:v", "libx264", "-pix_fmt", "yuv420p", source])
        out = c.receive(self.root, "S01", source, d.sha(source), key)
        self.assertEqual(out["sha256"], d.sha(source))
        self.assertFalse(self.calls)
        self.assertNotIn("S01", c.plan(self.root)["routes"])

    def test_lost_push_and_failed_job(self):
        key = c.prepare(self.root, "S01")["request"]

        def lose_ack(*args):
            result = self.fake(*args)
            if args[:2] == ("kernels", "push"):
                raise TimeoutError
            return result

        with patch.object(c, "cli", side_effect=lose_ack), self.assertRaises(TimeoutError):
            c.start(self.root, "S01", key)
        self.assertEqual(c.plan(self.root)["state"], "reconcile")
        self.state = "ERROR"
        self.assertEqual(c.collect(self.root, "S01")["state"], "failed")
        self.model(c.w.z.WAN.model)
        self.assertEqual(shot.recommend(self.root, "S01")["state"], "failed")
        with self.assertRaises(ValueError):
            shot.run(self.root, "S01", execute=shot.prepare(self.root, "S01")["request"])
        self.assertNotIn("S01", c.w.scan(self.root)["eligible"])
        self.assertEqual(self.calls.count(("kernels", "push")), 1)

    def test_confirmed_web_failure_not_reissued(self):
        self.model(c.FLOW)
        key = c.prepare(self.root, "S01")["request"]
        c.ticket(self.root, "S01", key, 10, 10)
        self.assertEqual(c.collect(self.root, "S01")["state"], "web_handoff")
        c.flow_failed(self.root, "S01", key)
        self.assertEqual(c.plan(self.root)["holds"]["S01"], "failed")
        with self.assertRaises(ValueError):
            c.ticket(self.root, "S01", key, 10, 10)
        self.assertFalse(self.calls)

    def test_unknown_quota_or_owner(self):
        with patch.object(c, "cli", return_value="resource,remaining,total\nGPU,1.00h,45.00h\n"):
            with self.assertRaises(ValueError):
                c.gpu()
        key = c.prepare(self.root, "S01")["request"]
        c.start(self.root, "S01", key)
        with patch.object(c, "owner", return_value="switched"), self.assertRaises(ValueError):
            c.collect(self.root, "S01")
        self.assertNotIn(("kernels", "status"), self.calls)

    def test_hf_direct_delegation(self):
        self.model(c.w.z.WAN.model)
        key = c.prepare(self.root, "S01")["request"]
        preview = c.w.preview(self.root, ["S01"])
        with patch.object(c.w, "check", return_value=dict(**preview, batch="bound")), \
                patch.object(c.w, "execute") as run:
            c.start(self.root, "S01", key)
            run.assert_called_once_with(self.root, ["S01"], "bound")
        self.assertFalse(self.calls)

    def test_private_prompt_rejected_before_reservation(self):
        self.node["public_prompt"] = "https://example.org/private"
        self.model(c.KG)
        self.assertEqual(c.plan(self.root)["holds"]["S01"], "verify_prompt_or_plan")
        with self.assertRaises(ValueError):
            c.start(self.root, "S01", "0"*64)
        self.assertFalse(self.calls)
