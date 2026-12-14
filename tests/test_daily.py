import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import director as d, zerogpu as z
from scripts.daily import wan as w


class Daily(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "demo"
        d.init(self.root, "demo", example=True)
        node = d.read(self.root, "shots.json")["shots"][0]
        self.nodes = [dict(node, shot_id=s, scene_id=scene, notes="not for sharing",
                           public_prompt="A fir cone rolls on moss " + s)
                      for s, scene in (("A", "one"), ("B", "one"), ("C", "two"))]
        self.nodes[1]["entry"] = node["exit"]
        self.save()
        self.posts = []
        self.quota = self.enterContext(patch.object(w, "account", return_value=self.balance(300)))
        self.enterContext(patch.object(z, "probe", return_value={"reservation_s": 50}))
        self.enterContext(patch.object(w, "open_space", side_effect=self.fake))
        self.enterContext(patch.object(z, "request", side_effect=AssertionError("network")))

    def save(self):
        (self.root / "shots.json").write_text(json.dumps(
            dict(schema_version=1, shots=self.nodes)), encoding="utf8")

    def balance(self, left):
        return ("account-hash", {"remaining_s": left, "reset_utc": None}, "Bearer mock")

    def fake(self, req):
        self.assertEqual(req.get_header("X-hf-authorization"), "Bearer mock")
        self.assertIsNone(req.get_header("Authorization"))
        if req.data:
            self.posts.append(req.data)
            return io.BytesIO(json.dumps({"event_id": "b"*32}).encode())
        if "/queue/data" in req.full_url:
            result = dict(msg="process_completed", event_id="b"*32, success=True,
                          output={"data": [{"url": z.WAN.host+"/gradio_api/file=/tmp/movie.mp4"}]})
            return io.BytesIO(b"data: " + json.dumps(result).encode() + b"\n")
        return io.BytesIO(b"0000ftyp" + bytes(64))

    def test_queue(self):
        queue = w.scan(self.root)
        self.assertEqual(queue["eligible"], ["A", "C"])
        self.assertNotIn("not for sharing", str(queue))
        self.quota.assert_not_called()
        self.assertFalse((self.root / ".local").exists())

    def test_budget_and_next_day(self):
        ids = ["A", "C"]
        key = w.check(self.root, ids)["batch"]
        self.quota.side_effect = [self.balance(50), self.balance(49)]
        meta = dict(duration=5, audio=False, sync=True, width=832, height=480, frames=81, fps="16")
        with patch.object(z.media, "probe", return_value=meta), patch.object(z.media, "ff"):
            out = w.execute(self.root, ids, key)
            self.assertEqual(out["state"], "insufficient")
            self.assertEqual(out["received"][0]["shot"], "A")
            self.assertEqual(w.scan(self.root)["eligible"], ["C"])
            self.quota.side_effect = None
            next_key = w.check(self.root, ["C"])["batch"]
            self.assertEqual(w.execute(self.root, ["C"], next_key)["state"], "review")
        self.assertEqual(len(self.posts), 2)
        self.assertNotIn(b"not for sharing", self.posts[0])
        self.assertEqual(d.read(self.root,"shots.json")["shots"], self.nodes)
        for path in self.root.rglob("*.json"):
            self.assertNotIn("Bearer mock", path.read_text(encoding="utf8"))

    def test_changed_prompt(self):
        key = w.check(self.root, ["A"])["batch"]
        self.nodes[0]["public_prompt"] += " quietly"
        self.save()
        with self.assertRaises(ValueError):
            w.execute(self.root, ["A"], key)
        self.assertFalse(self.posts)

    def test_disconnect(self):
        key = w.check(self.root, ["A"])["batch"]
        with patch.object(w, "open_space", side_effect=TimeoutError) as post:
            outcome = w.execute(self.root, ["A"], key)
            self.assertEqual(outcome["state"], "reconcile")
            self.assertEqual(w.collect(self.root, "A")["state"], "reconcile")
            self.assertEqual(post.call_count, 1)
        self.assertFalse(w.scan(self.root)["eligible"])
        self.assertFalse(self.posts)

    def test_free_only(self):
        user = dict(type="user", id="demo", isPro=False, orgs=[])
        quota = dict(base=300, current=49.99, resetsAt="2026-01-01T00:00:00Z")
        self.assertEqual(w.validate(user, quota)[1]["remaining_s"], 49.99)
        for change in (dict(isPro=True), dict(orgs=["team"]), dict(id=""), dict(type="org")):
            with self.assertRaises(ValueError):
                w.validate(dict(user, **change), quota)
        for change in (dict(base=600), dict(overquotaUsed=1), dict(current=float("nan")),
                       dict(current=True), dict(current=301), dict(current=None)):
            with self.assertRaises(ValueError):
                w.validate(user, dict(quota, **change))
        self.quota.return_value = self.balance(49.99)
        check = w.check(self.root, ["A"])
        self.assertEqual(check["fits"], 0)
        self.assertEqual(w.execute(self.root, ["A"], check["batch"])["state"], "insufficient")
        self.assertFalse((self.root / ".local").exists())

    def test_scope(self):
        for ids in ([], ["A", "A"], ["B"], ["A", "B"]):
            with self.assertRaises(ValueError):
                w.preview(self.root, ids)
        self.nodes[0]["request_shot"] = "old-trial"
        self.nodes[2]["public_prompt"] = "https://example.org/private"
        self.save()
        self.assertEqual(w.scan(self.root)["holds"]["A"], "linked_order")
        with self.assertRaises(ValueError):
            w.check(self.root, ["C"])
        self.quota.assert_not_called()

    def test_other_account_or_competing_reservation(self):
        key = w.check(self.root, ["A"])["batch"]
        self.quota.return_value = ("other", *self.balance(300)[1:])
        with self.assertRaises(ValueError):
            w.execute(self.root, ["A"], key)

        def reserve():
            w.slot(self.root, "A").mkdir(parents=True)
            return self.balance(300)

        self.quota.side_effect = reserve
        with self.assertRaises(FileExistsError):
            w.execute(self.root, ["A"], key)
        self.assertFalse(self.posts)

    def test_transport(self):
        original = z.request
        with w.transport("Bearer mock", "a"*32, "cone"):
            with self.assertRaises(ValueError):
                z.request("https://example.org/movie.mp4")
            with self.assertRaises(ValueError):
                z.submit("a"*32, z.WAN, prompt="other")
            z.submit("a"*32, z.WAN, prompt="cone")
            with self.assertRaises(ValueError):
                z.submit("a"*32, z.WAN, prompt="cone")
        self.assertIs(z.request, original)
        self.assertEqual(len(self.posts), 1)

    def test_rejection_stops_batch(self):
        ids = ["A", "C"]
        key = w.check(self.root, ids)["batch"]

        def denied(req):
            if req.data:
                return self.fake(req)
            msg = dict(event_id="b"*32, msg="process_completed", success=False,
                       output={"error": "GPU quota exceeded"})
            return io.BytesIO(b"data: " + json.dumps(msg).encode() + b"\n")

        with patch.object(w, "open_space", side_effect=denied):
            self.assertEqual(w.execute(self.root, ids, key)["reason"], "quota")
        self.assertEqual(w.scan(self.root)["holds"]["A"], "failed")
        with self.assertRaises(ValueError):
            w.execute(self.root, ids, key)
        self.assertEqual(len(self.posts), 1)

    def test_resume_and_verify_real_media(self):
        key = w.check(self.root, ["A"])["batch"]
        with patch.object(z, "status", side_effect=TimeoutError):
            self.assertEqual(w.execute(self.root, ["A"], key)["state"], "reconcile")
        clip = self.root / "test.mp4"
        z.media.ff(["-f", "lavfi", "-i", "color=size=832x480:rate=16", "-frames:v", "81",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", clip])

        def resume(req):
            self.assertIsNone(req.data)
            return io.BytesIO(clip.read_bytes()) if "/file=" in req.full_url else self.fake(req)

        with patch.object(w, "open_space", side_effect=resume):
            out = w.collect(self.root, "A")
            self.assertEqual(out["sha256"], d.sha(clip))
        self.quota.reset_mock()
        self.assertEqual(w.collect(self.root, "A"), out)
        self.quota.assert_not_called()
        self.assertEqual(w.scan(self.root)["review_files"]["A"], out["file"])
        self.assertEqual(len(self.posts), 1)
        Path(out["file"]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            w.scan(self.root)


class Hub(unittest.TestCase):
    def test_account_with_stubbed_dependencies(self):
        from types import ModuleType
        from unittest.mock import MagicMock
        hub, utils = ModuleType("huggingface_hub"), ModuleType("huggingface_hub.utils")
        hub.constants = MagicMock(ENDPOINT=w.HUB)
        utils.build_hf_headers = MagicMock(return_value={"authorization": "Bearer mock"})
        http = MagicMock()
        client = http.Client.return_value.__enter__.return_value
        client.get.return_value.raise_for_status.return_value.json.side_effect = [
            dict(type="user", id="demo", orgs=[], isPro=False), dict(current=61, base=300)]
        with patch.dict("sys.modules", {"huggingface_hub": hub, "huggingface_hub.utils": utils,
                                        "httpx": http}), patch.dict("os.environ", {}, clear=True):
            identity, info, auth = w.account()
            self.assertEqual(info["remaining_s"], 61)
            self.assertNotIn(auth, identity)
            self.assertEqual([c.args[0] for c in client.get.call_args_list],
                             ["/api/whoami-v2", "/api/spaces/zero-gpu/quota"])
            self.assertFalse(http.Client.call_args.kwargs["follow_redirects"])
            with patch.dict("os.environ", {"HF_BILL_TO": "team"}), self.assertRaises(ValueError):
                w.account()
            http.Client.assert_called_once()
