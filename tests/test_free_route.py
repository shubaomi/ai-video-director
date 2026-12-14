import hashlib
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from scripts import bigmodel as bm, director as d, shot, zerogpu as z

FREE = "> | CogVideoX-Flash | 视频生成 | 多分辨率 | 免费 | 不支持 |".encode()


class FreeRoute(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/"demo"
        d.init(self.root, "demo", example=True)
        self.node = d.read(self.root, "shots.json")["shots"][0]
        self.save("auto-free")
        for stub in [patch.dict(os.environ, {"ZHIPUAI_API_KEY": ""}),
                     patch.object(bm, "open_url", side_effect=AssertionError("network")),
                     patch.object(z, "request", side_effect=AssertionError("network"))]:
            stub.start()
            self.addCleanup(stub.stop)

    def save(self, model):
        self.node["model"] = model
        (self.root/"shots.json").write_text(json.dumps(
            dict(schema_version=1, shots=[self.node])), encoding="utf8")

    def route(self):
        return shot.run(self.root, "S01", route=True)

    def denied(self, reason="quota"):
        order = self.root/".local"/"wan"/("a"*64)/"00000000"
        order.mkdir(parents=True)
        d.write(order/"pending.json", request="b"*64, created=time.time(), service={})
        d.write(order/"result.json", request="b"*64, state="failed", reason=reason)

    def test_empty_pool_and_lock(self):
        self.assertEqual(self.route()["provider"], "wan")
        self.assertFalse((self.root/".local").exists())
        self.denied()
        self.assertEqual(self.route()["state"], "blocked")
        os.environ["ZHIPUAI_API_KEY"] = "dummy"
        self.assertEqual(self.route()["provider"], "bigmodel")
        self.save(z.WAN.model)
        self.assertEqual(self.route()["state"], "blocked")

    def test_public_probe_fallback_preview_only(self):
        os.environ["ZHIPUAI_API_KEY"] = "dummy"
        with patch.object(z, "probe", side_effect=TimeoutError) as first, patch.object(
                bm, "probe", return_value={"stage": "price_only"}) as second:
            result = shot.run(self.root, "S01", check=True)
        first.assert_called_once_with(z.WAN)
        second.assert_called_once_with()
        self.assertEqual(result["provider"], "bigmodel")
        self.assertEqual(result["reasons"]["wan"], "probe_failed")
        self.assertTrue(result["requires_pin"])
        self.assertEqual(result["state"], "dry_run")
        self.assertFalse((self.root/".local").exists())
        self.save(bm.MODEL)
        self.assertEqual(self.route()["request"], result["request"])
        self.assertFalse(self.route()["requires_pin"])

    def test_no_switch_on_throttle_or_extra_long_prompt(self):
        self.denied("rate limit")
        self.assertEqual(self.route()["reasons"]["wan"], "rate_limit")
        os.environ["ZHIPUAI_API_KEY"] = "dummy"
        self.node["public_prompt"] = "x"*513
        self.save("auto-free")
        self.assertEqual(self.route()["state"], "blocked")

    def test_price_and_identity(self):
        for row in ["", "| CogVideoX-Flash | 视频生成 | 多分辨率 | 0.1 | 不支持 |",
                    "| CogVideoX-3 | 视频生成 | 多分辨率 | 免费 | 不支持 |"]:
            with self.assertRaises(ValueError):
                bm.check_price(row)
        bm.check_price("> | CogVideoX-Flash | 视频生成 | 多分辨率 | 免费 | 不支持 |")
        for url in ["file:///tmp/a.mp4","https://cdn.bigmodel.cn.evil.org/a.mp4",
                    "https://cdn.bigmodel.cn@evil.org/a.mp4","https://localhost/a.mp4"]:
            with self.assertRaises(ValueError):
                bm.fetch(self.root, url)

    def test_no_key_or_unpinned_submission(self):
        self.save(bm.MODEL)
        self.assertEqual(self.route()["state"], "blocked")
        os.environ["ZHIPUAI_API_KEY"] = "dummy"
        key = self.route()["request"]
        self.save("auto-free")
        with self.assertRaises(ValueError):
            shot.run(self.root, "S01", execute=key)
        self.assertFalse((self.root/".local").exists())

    def test_failed_digest_not_offered_again(self):
        self.save(z.WAN.model)
        key = self.route()["request"]
        order = self.root/".local"/"wan"/shot.router.digest("S01")/"00000000"
        order.mkdir(parents=True)
        d.write(order/"pending.json", request=key, created=0)
        d.write(order/"result.json", request=key, state="failed", reason="quota")
        self.assertEqual(self.route()["reasons"]["wan"], "failed_request")

    def test_no_price_only_execution(self):
        os.environ["ZHIPUAI_API_KEY"] = "dummy"
        self.save(bm.MODEL)
        with self.assertRaisesRegex(ValueError, "no-charge"):
            shot.run(self.root, "S01", execute=self.route()["request"])
        self.assertFalse((self.root/".local").exists())

    def test_unrelated_or_unbound_response_cannot_release_lock(self):
        d.write(self.root/"event.json", request="demo", event="task",
                trace=shot.router.digest("ours"))
        for fields in [dict(id="other", request_id="ours"), dict(request_id="another"), {}]:
            with patch.object(bm,"api",return_value=dict(task_status="FAIL", **fields)):
                with self.assertRaises(ValueError):
                    bm.recover(self.root, "demo")
            self.assertFalse((self.root/"result.json").exists())

    def test_unreceipted_local_media_must_match(self):
        path = self.root/"shot.mp4"
        path.write_bytes(b"0000ftyp-existing")
        with patch.object(bm,"open_url", return_value=io.BytesIO(b"0000ftyp-new")):
            with self.assertRaisesRegex(ValueError, "local media"):
                bm.fetch(self.root, "https://cdn.bigmodel.cn/test.mp4")
        self.assertEqual(path.read_bytes(),b"0000ftyp-existing")

    def test_unknown_no_cross_provider_post(self):
        os.environ["ZHIPUAI_API_KEY"] = "dummy"
        self.save(bm.MODEL)
        key = self.route()["request"]
        with patch.object(bm,"probe",return_value={}), patch.object(
                bm,"submit",side_effect=TimeoutError) as post:
            with self.assertRaises(TimeoutError):
                shot.run(self.root, "S01", execute=key, verified_zero_spend=True)
            self.save(z.WAN.model)
            self.assertEqual(self.route()["state"], "reconcile")
            with self.assertRaises(ValueError):
                shot.run(self.root, "S01", execute=shot.prepare(self.root,"S01")["request"])
            self.assertEqual(shot.run(self.root,"S01",resume=key)["state"],"reconcile")
            self.assertEqual(post.call_count, 1)

    def test_price_drift_before_post(self):
        os.environ["ZHIPUAI_API_KEY"] = "dummy"
        self.save(bm.MODEL)
        with patch.object(bm,"open_url",return_value=io.BytesIO(FREE+b"\nnew terms")), patch.object(
                bm,"submit") as post:
            with self.assertRaisesRegex(ValueError, "pricing terms"):
                shot.run(self.root, "S01", execute=self.route()["request"], verified_zero_spend=True)
            post.assert_not_called()
        self.assertFalse((self.root/".local").exists())

    @patch.object(bm,"PRICE_VERSION",hashlib.sha256(FREE).hexdigest())
    def test_bigmodel_lifecycle_and_redaction(self):
        os.environ["ZHIPUAI_API_KEY"] = "unit-test-value"
        self.save(bm.MODEL)
        key = self.route()["request"]
        url = "https://cdn.bigmodel.cn/test.mp4?sig=private-marker"
        responses = [
            io.BytesIO(FREE),
            io.BytesIO(json.dumps(dict(model=bm.MODEL,id="fake-12",request_id="trace")).encode()),
            io.BytesIO(json.dumps(dict(model=bm.MODEL,task_status="PROCESSING",request_id="trace")).encode()),
            io.BytesIO(json.dumps(dict(model=bm.MODEL,task_status="SUCCESS",request_id="trace",
                                       video_result=[dict(url=url)])).encode()),
            io.BytesIO(b"0000ftyp-transport-fixture")]
        metadata = dict(width=1920,height=1080,sync=True,duration=5,audio=False,fps="30")
        with patch.object(bm,"open_url",side_effect=responses) as net, patch.object(
                bm.media,"probe",return_value=metadata), patch.object(bm.media,"ff"):
            self.assertEqual(shot.run(self.root,"S01",execute=key,verified_zero_spend=True)["state"],"reconcile")
            result = shot.run(self.root,"S01",resume=key)
            self.assertEqual(result["state"],"received")
            self.assertEqual(shot.run(self.root,"S01",resume=key),result)
            self.assertEqual(net.call_count,5)
            price, submit, query1, query2, download = [c.args[0] for c in net.call_args_list]
            self.assertEqual((price,download),(bm.PRICING,url))
            self.assertEqual(submit.full_url,bm.SUBMIT)
            self.assertEqual(json.loads(submit.data),bm.payload(self.node["public_prompt"]))
            for req in [query1,query2]:
                self.assertEqual(req.full_url,bm.QUERY+"fake-12")
                self.assertIsNone(req.data)
        for f in (self.root/".local").rglob("*.json"):
            for private in ("unit-test-value","private-marker",self.node["public_prompt"]):
                self.assertNotIn(private,f.read_text(encoding="utf8"))

    def test_refusals_not_automatic_fallback(self):
        os.environ["ZHIPUAI_API_KEY"] = "dummy"
        self.save(bm.MODEL)
        error = urllib.error.HTTPError(bm.SUBMIT,429,"",{},io.BytesIO(
            b'{"error":{"code":"1302","message":"private"}}'))
        with patch.object(bm,"probe",return_value={}),patch.object(
                bm,"api",side_effect=error) as api:
            result = shot.run(self.root,"S01",execute=self.route()["request"],verified_zero_spend=True)
            self.assertEqual(result["reason"],"rate limit")
            self.assertNotIn("private",str(result))
            self.assertEqual(api.call_count,1)
            self.assertEqual(self.route()["state"],"blocked")
