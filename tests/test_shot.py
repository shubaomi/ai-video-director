import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import director as d, shot, zerogpu as z


class Scene(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        d.init(self.root, "fixture")
        project = d.read(self.root, "project.json")
        project["brief"].update(frames=81, fps="16", width=832, height=480,
                                required=["roll"], audio="mute")
        (self.root / "project.json").write_text(json.dumps(project), encoding="utf8")
        self.node = dict(shot_id="a", scene_id="table", cast="pine:1", model=z.WAN.model,
                         entry="table", exit="ground", beats=["roll"], review="planned",
                         action={k:"internal notes" for k in d.ACT},
                         public_prompt="A pinecone rolls off a wooden table.")
        self.save()
        network = patch.object(z, "request", side_effect=AssertionError("unexpected network"))
        network.start()
        self.addCleanup(network.stop)

    def save(self):
        (self.root / "shots.json").write_text(json.dumps(dict(
            schema_version=1, shots=[self.node])), encoding="utf8")

    def test_preview_and_binding(self):
        dry = shot.run(self.root, "a")
        self.assertFalse((self.root / ".local").exists())
        self.assertNotIn("internal notes", str(dry))
        self.node["public_prompt"] += " It bounces."
        self.save()
        with self.assertRaises(ValueError):
            shot.run(self.root, "a", execute=dry["request"])

    def test_offline_example(self):
        project = self.root.parent / "demo"
        d.init(project, "demo", example=True)
        self.assertEqual(shot.run(project, "S01")["state"], "dry_run")
        self.assertEqual(d.plan(project)["pending"], ["S01"])
        with self.assertRaises(FileExistsError):
            d.init(project, "demo", example=True)
        with self.assertRaises(ValueError):
            d.build(project)

    def test_private_and_forbidden(self):
        for value in ("", "https://example.com/file", "line\n2", "C:\\private.mov"):
            self.node["public_prompt"] = value
            self.save()
            with self.assertRaises(ValueError):
                shot.run(self.root, "a")
        self.node.update(public_prompt="A pinecone", review="rejected")
        self.save()
        with self.assertRaises(ValueError):
            shot.run(self.root, "a")

    def test_unknown_blocks_replacement(self):
        key = shot.run(self.root, "a")["request"]
        with patch.object(z, "probe", return_value={}), patch.object(
                z, "submit", side_effect=TimeoutError) as post:
            with self.assertRaises(TimeoutError):
                shot.run(self.root, "a", execute=key)
            self.node["public_prompt"] = "Another pinecone."
            self.save()
            self.assertEqual(shot.run(self.root, "a", resume=key)["state"], "reconcile")
            with self.assertRaises(ValueError):
                shot.run(self.root, "a", execute=shot.run(self.root, "a")["request"])
            self.assertEqual(post.call_count, 1)

    def test_round_trip_no_automatic_selection(self):
        key = shot.run(self.root, "a")["request"]
        url = z.WAN.host + "/gradio_api/file=/tmp/test.mp4"
        def download(root, url, model, **kwargs):
            path = root / kwargs["name"]
            path.write_bytes(b"test-only")
            return dict(state="received", file=path.name, sha256=d.sha(path))
        with patch.object(z, "probe", return_value={}), patch.object(
                z, "get_json", return_value={"event_id":"b"*32}) as post, patch.object(
                z, "status", return_value=dict(state="ready", url=url)), patch.object(
                z, "fetch", side_effect=download):
            reply = shot.run(self.root, "a", execute=key)
            self.assertEqual(reply, shot.run(self.root, "a", resume=key))
            self.assertEqual(reply, shot.run(self.root, "a", execute=key))
            self.assertEqual(post.call_count, 1)
            data = post.call_args.args[1]
            self.assertEqual(data["data"][0], self.node["public_prompt"])
            self.assertNotIn("bowl", data["data"][3])
            self.assertEqual(data["data"][3], shot.run(self.root, "a")["negative_prompt"])
            self.assertNotIn("internal notes", str(data))
            self.assertNotIn(self.node["public_prompt"], str(list(reply.values())))
            self.assertEqual(d.plan(self.root)["route"], "review")
            self.assertTrue((self.root/reply["file"]).is_file())
