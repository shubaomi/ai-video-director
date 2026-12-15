"""Studio integration: synthetic footage, local project and fake transport only."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import director as d, media
from scripts.daily import studio as s, dispatch as q

w = q.w


class Studio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.samples = []
        for n, pattern in enumerate(("color=black", "testsrc2", "color=white")):
            path = Path(cls.tmp.name)/f"{n}.mp4"
            media.ff(["-f", "lavfi", "-i", pattern + (":" if n != 1 else "=") +
                      "size=832x480:rate=16", "-frames:v", "81", "-c:v", "libx264", path])
            cls.samples.append(path.read_bytes())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"movie"
        d.init(self.root, "test", example=True)
        self.nodes = d.read(self.root, "shots.json")["shots"]
        self.nodes[0].update(model="auto-free", public_variants=["A different movement."])
        self.save()
        self.now = 1000000000
        self.enterContext(patch.object(s, "now", side_effect=lambda: self.now))
        self.account = self.enterContext(patch.object(w, "account", return_value=("id", {"remaining_s": 50}, "test")))
        self.enterContext(patch.object(w.z, "probe", return_value={"reservation_s": 50}))
        self.submit = self.enterContext(patch.object(w.z, "submit", return_value="b"*32))
        self.enterContext(patch.object(q.c, "cli", side_effect=AssertionError("no live notebook")))
        self.enterContext(patch.object(w.z, "status", return_value=dict(
            state="ready", url=w.HOST + "/gradio_api/file=/tmp/test.mp4")))
        self.clips = [1]
        self.enterContext(patch.object(w, "open_space", side_effect=lambda _: io.BytesIO(
            self.samples[self.clips.pop(0)])))

    def save(self):
        (self.root/"shots.json").write_text(json.dumps(dict(schema_version=1, shots=self.nodes)))

    def preview(self, days=1):
        return s.preview(self.root, [n["shot_id"] for n in self.nodes], ["hf"], days, "licensed")

    def start(self, days=1):
        self.key = self.preview(days)["key"]
        return s.advance(self.root, self.key, start=self.preview(days))

    def judge(self, result, verdict="accept"):
        return s.advance(self.root, self.key, decision=(result["reviews"][0]["token"], verdict,
                         "Synthetic test only; frames 0, 40, 80 verified in fixture."))

    def test_equal_luma_wipe_is_not_frozen(self):
        clip = self.root.parent/"wipe.mp4"
        media.ff(["-f", "lavfi", "-i",
                  "nullsrc=s=320x180:r=12:d=1,geq=lum=128:cb='if(lt(X,20*N),40,220)':cr=128",
                  "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", clip])
        view = s.screening.inspect(self.root, clip, self.nodes[0], None)
        self.assertTrue(view["inspect_subtle_motion"])
        self.assertFalse(view["still"])

    def visual(self, ready=False):
        node = self.nodes[0]
        for key in ("public_prompt", "public_variants"):
            del node[key]
        node.update(model="studio-render:1", cast="ink:1", motion_required=True,
                    local_design=dict(focus="visual", why="precise timing", check="edge moves"),
                    action=dict(intent="reveal", change="edge sweeps right", settle="clear"))
        if ready:
            node.update(asset=d.ingest(self.root, Path(self.tmp.name)/"1.mp4", "owned"),
                        review="received")
        self.save()

    def test_local_missing_never_prompts_or_dispatches(self):
        self.visual()
        self.assertEqual(d.plan(self.root)["create_local"], ["S01"])
        self.assertFalse(q.preview(self.root, ["S01"], ["hf"], ["S01"])["jobs"])
        self.assertEqual(self.preview()["max_orders"], 0)
        self.assertEqual(self.start()["holds"]["S01"], "create_local")
        self.account.assert_not_called()
        self.submit.assert_not_called()

    def test_local_render_to_candidate_without_providers(self):
        project = d.brief(self.root)
        project["brief"].update(audio="keep", deliverable="master")
        (self.root/"project.json").write_text(json.dumps(project), encoding="utf8")
        self.visual(ready=True)
        self.assertEqual(d.plan(self.root)["create_local"], [])
        spec = s.preview(self.root, ["S01"], [], 1, "owned")
        self.key = spec["key"]
        screen = s.advance(self.root, self.key, start=spec)
        self.assertEqual(screen["reviews"][0]["local_design"]["check"], "edge moves")
        result = self.judge(screen)
        self.assertEqual(result["state"], "candidate")
        self.assertFalse(result["approved"])
        self.assertEqual(Path(result["file"]).read_bytes(), self.samples[1])
        self.account.assert_not_called()
        self.submit.assert_not_called()

    def test_mixed_only_schedules_external_scene(self):
        self.nodes.append(dict(self.nodes[0], shot_id="S02", scene_id="side"))
        self.visual(ready=True)
        self.assertEqual(list(self.preview()["prompts"]), ["S02"])
        result = self.start()
        self.assertEqual([v["shot"] for v in result["reviews"]], ["S01", "S02"])
        self.assertEqual(self.submit.call_count, 1)

    def test_local_motion_change_invalidates_static_selection(self):
        self.visual()
        node = self.nodes[0]
        node.update(motion_required=False, review="selected", evidence="static fixture",
                    asset=d.ingest(self.root, Path(self.tmp.name)/"0.mp4", "owned"))
        node["selection"] = d.selection_key(node)
        node["motion_required"] = True
        self.save()
        self.assertEqual(d.plan(self.root)["pending"], ["S01"])
        self.assertEqual(self.start()["state"], "blocked")
        self.submit.assert_not_called()

    def test_local_design_does_not_adopt_old_order(self):
        self.assertEqual(self.start()["state"], "screen")
        self.visual()
        with self.assertRaisesRegex(ValueError, "prior order"):
            w.scan(self.root, all_models=True)
        with self.assertRaisesRegex(ValueError, "prior order"):
            self.preview()
        self.assertEqual(self.submit.call_count, 1)

    def test_local_collision_cannot_hide_pending_order(self):
        self.submit.side_effect = TimeoutError
        with patch.object(q, "sleep"):
            self.start()
        self.nodes.append(dict(self.nodes[0], shot_id="S02", scene_id="side"))
        self.visual()
        with self.assertRaisesRegex(ValueError, "prior order"):
            q.preview(self.root, ["S02"], ["hf"], [])
        with self.assertRaisesRegex(ValueError, "prior order"):
            d.build(self.root)
        self.assertIn("reconcile", w.ledger(self.root)[0].values())
        self.assertEqual(self.submit.call_count, 1)

    def test_visual_contract_cannot_substitute_for_performance_or_public_request(self):
        self.visual()
        node = self.nodes[0]
        for override in [dict(local_design=dict(node["local_design"], focus="performance")),
                         dict(local_design=dict(node["local_design"], check=" ")),
                         dict(model="auto-free"), dict(public_prompt="Never send this.")]:
            with self.subTest(override=override), patch.dict(node, override):
                self.save()
                with self.assertRaises(ValueError):
                    self.preview()
        self.submit.assert_not_called()

    def test_staged_prompt_change_blocks_send(self):
        original = q.preview

        def tamper(work, *args, **kwargs):
            nodes = d.read(work, "shots.json")
            nodes["shots"][0]["public_prompt"] = "Unreviewed replacement."
            (work/"shots.json").write_text(json.dumps(nodes))
            return original(work, *args, **kwargs)

        with patch.object(q, "preview", side_effect=tamper):
            self.assertEqual(self.start()["state"], "blocked")
        self.submit.assert_not_called()

    def test_supplied_clip_does_not_hold_independent_scene(self):
        clip = self.root.parent/"test.mp4"
        clip.write_bytes(self.samples[1])
        self.nodes.append(dict(self.nodes[0], shot_id="S02", scene_id="side"))
        self.nodes[0].update(model="local", asset=d.ingest(self.root, clip, "owned"), review="received")
        self.save()
        result = self.start()
        self.assertEqual([r["shot"] for r in result["reviews"]], ["S01", "S02"])
        self.assertEqual(self.submit.call_count, 1)

    def test_dry_run_change_and_scope(self):
        p = self.preview()
        self.assertFalse((self.root/".local").exists())
        self.nodes[0]["public_variants"] = ["New prompt"]
        self.save()
        with self.assertRaises(ValueError):
            s.advance(self.root, p["key"], start=p)
        self.nodes[0]["public_variants"] = ["file:///private"]
        self.save()
        with self.assertRaises(ValueError):
            self.preview()
        self.account.assert_not_called()

    def test_review_retake_then_build_original_untouched(self):
        original = d.sha(self.root/"shots.json")
        self.clips = [1, 1]
        r = self.start()
        self.assertEqual(r["state"], "screen")
        self.assertTrue(Path(r["reviews"][0]["sheets"][0]).is_file())
        self.assertEqual(self.submit.call_count, 1)
        v = self.judge(r, "reject")
        self.assertEqual(self.submit.call_count, 2)
        self.assertNotEqual(r["reviews"][0]["token"], v["reviews"][0]["token"])
        with self.assertRaises(ValueError):
            self.judge(r)
        result = self.judge(v)
        self.assertEqual(result["state"], "candidate")
        self.assertEqual(d.sha(Path(result["file"])), result["sha256"])
        self.assertFalse((self.root/"review.json").exists())
        self.assertEqual(d.sha(self.root/"shots.json"), original)
        self.assertEqual(s.advance(self.root, self.key)["state"], "candidate")
        self.assertEqual(self.submit.call_count, 2)

    def test_frozen_retake_exhausts(self):
        self.nodes[0]["motion_required"] = True
        self.save()
        self.clips = [0, 2]
        self.assertEqual(self.start()["state"], "blocked")
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(s.advance(self.root, self.key)["state"], "blocked")
        self.assertEqual(self.submit.call_count, 2)

    def test_quota_cooldown_resume_expiry(self):
        self.account.return_value = ("id", {"remaining_s": 0}, "test")
        wait = self.start(days=4)
        self.assertEqual(wait["state"], "waiting")
        self.assertEqual(s.advance(self.root, self.key)["state"], "waiting")
        self.assertEqual(self.account.call_count, 1)
        self.now = wait["next_utc"]
        self.account.return_value = ("id", {"remaining_s": 50}, "test")
        self.assertEqual(s.advance(self.root, self.key)["state"], "screen")
        self.now += 5*86400
        self.assertEqual(s.advance(self.root, self.key)["state"], "expired")
        self.assertEqual(self.submit.call_count, 1)

    def test_stop_and_idle_limit(self):
        self.account.return_value = ("id", {"remaining_s": 0}, "test")
        wait = self.start(days=10)
        for i in range(1, s.MAX_IDLE):
            self.now = wait["next_utc"]
            wait = s.advance(self.root, self.key)
        self.assertEqual(wait["state"], "blocked")
        self.assertEqual(self.account.call_count, s.MAX_IDLE)
        wait = self.start(days=7)
        self.now = wait["next_utc"]
        s.advance(self.root, self.key, stop=True)
        self.assertEqual(s.advance(self.root, self.key)["state"], "stopped")
        self.submit.assert_not_called()

    def test_locked_sequence_and_real_assembly(self):
        self.nodes.append(dict(self.nodes[0], shot_id="S02", entry=self.nodes[0]["exit"]))
        self.save()
        project = d.brief(self.root)
        project["brief"].update(frames=162, deliverable="master")
        (self.root/"project.json").write_text(json.dumps(project))
        self.clips = [1, 1]
        first = self.start()
        self.assertEqual(self.submit.call_count, 1)
        second = self.judge(first)
        self.assertEqual(second["reviews"][0]["previous"]["shot"], "S01")
        self.assertEqual(self.submit.call_count, 2)
        result = self.judge(second)
        self.assertEqual(result["state"], "candidate")
        self.assertEqual(media.probe(Path(result["file"]))["frames"], 162)
        self.assertFalse(w.scan(self.root)["eligible"])

    def test_pending_never_reissued(self):
        self.submit.side_effect = TimeoutError
        with patch.object(q, "sleep"):
            wait = self.start(days=5)
            self.now = wait["next_utc"]
            s.advance(self.root, self.key)
        self.assertEqual(self.submit.call_count, 1)

    def test_existing_kaggle_receipt_no_new_job(self):
        offer = q.preview(self.root, ["S01"], ["kaggle"], [])["jobs"]["S01"][0]
        order = q.c.reserve_slot(self.root, offer)
        clip = self.root.parent/"test.mp4"
        clip.write_bytes(self.samples[1])
        q.c.save(order, d.read(order, "pending.json"), clip, d.sha(clip))
        spec = s.preview(self.root, ["S01"], ["kaggle"], 1, "licensed")
        result = s.advance(self.root, spec["key"], start=spec)
        self.assertEqual(result["state"], "screen")
        self.assertEqual(result["reviews"][0]["sha256"], d.sha(clip))
        self.submit.assert_not_called()

    def test_quota_switch_to_kaggle_then_local_cut(self):
        self.account.return_value = ("id", {"remaining_s": 0}, "test")
        spec = s.preview(self.root, ["S01"], ["hf", "kaggle"], 1, "licensed")
        self.key = spec["key"]
        calls = []

        def cli(*args):
            calls.append(args[1])
            if args[1] == "push":
                name = json.loads((Path(args[3])/"kernel-metadata.json").read_text())["id"]
                return "Kernel version 1 successfully pushed. https://www.kaggle.com/code/" + name
            if args[1] == "status":
                return 'job has status "KernelWorkerStatus.COMPLETE"'
            if args[1] == "output":
                (Path(args[4])/(args[2].split("/")[1]+".mp4")).write_bytes(self.samples[1])
                return ""
            raise AssertionError("unexpected command")

        with patch.object(q.c, "owner", return_value="tester"), patch.object(q.c, "cli", cli), \
                patch.object(q.c, "gpu", return_value={"state": "available"}):
            screen = s.advance(self.root, self.key, start=spec)
            self.assertEqual(screen["closed"]["hf"], "insufficient")
            self.assertEqual(self.judge(screen)["state"], "candidate")
        self.assertEqual(calls, ["push", "status", "output"])
        self.submit.assert_not_called()

    def test_stop_during_preflight(self):
        def cancel(_):
            s.advance(self.root, self.key, stop=True)
            return {"reservation_s": 50}

        with patch.object(w.z, "probe", side_effect=cancel):
            self.start()
        self.assertEqual(s.advance(self.root, self.key)["state"], "stopped")
        self.submit.assert_not_called()
