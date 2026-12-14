import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import zerogpu as z


class TestAnonymous(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "trial"

    def test_no_network_default(self):
        with patch.object(z, "request", side_effect=AssertionError):
            self.assertEqual(z.run(self.root)["state"], "dry_run")
            self.assertFalse(self.root.exists())

    def test_wan_needs_final_failure(self):
        with patch.object(z, "request", side_effect=AssertionError):
            self.root.mkdir()
            z.d.write(self.root/"result.json", state="reconcile", request=z.fingerprint(z.LTX))
            with self.assertRaises(ValueError):
                z.run(self.root, "submit", z.WAN)
            self.assertFalse((self.root/"wan").exists())

    def test_sse_failure_no_raw_error_or_resend(self):
        event = "a" * 32
        failure = dict(event_id=event, msg="process_completed", success=False,
                       output={"error":"quota exceeded 31 seconds secret_marker"})
        stream = io.BytesIO(b"data: " + json.dumps(failure).encode() + b"\n")
        with patch.object(z, "probe", return_value={}), patch.object(
                z, "submit", return_value=event) as post, patch.object(z, "request", return_value=stream):
            result = z.run(self.root, "submit")
            self.assertEqual(result["reason"], "quota")
            self.assertNotIn("secret_marker", str(result))
            self.assertEqual(z.run(self.root, "resume"), result)
            self.assertEqual(post.call_count, 1)

    def test_wan_result_and_wrong_event(self):
        url = z.WAN.host + "/gradio_api/file=/tmp/demo.mp4"
        msg = dict(msg="process_completed", success=True, output={"data":[{"video":{"url": url}}]})
        stream = io.BytesIO(b"".join(b"data: " + json.dumps(dict(msg, event_id=i)).encode() + b"\n"
                                     for i in ("wrong", "correct")))
        with patch.object(z, "request", return_value=stream):
            result = z.status("b"*32, "correct", z.WAN)
            self.assertEqual(result, dict(state="ready", url=url))
            self.assertEqual(stream.closed, True)
        with self.assertRaises(ValueError):
            z.file_url(url, z.LTX)
        self.assertEqual(z.payload(z.WAN)[0], z.payload()[0])
        self.assertEqual(z.seconds(z.WAN), 50)

    def test_no_redirect_or_auth(self):
        with self.assertRaises(ValueError):
            z.NoRedirect().redirect_request(None)
        with patch.object(z.urllib.request, "build_opener") as build:
            z.request(z.WAN.host + "/gradio_api/queue/join", {"data": z.payload(z.WAN)})
            req = build.return_value.open.call_args.args[0]
            self.assertEqual(set(req.headers), {"Content-type"})
        with self.assertRaises(ValueError):
            z.request("https://example.com")

    def test_immutable_payload(self):
        data = z.payload()
        self.assertEqual(data[2:4], [None, None])
        self.assertEqual(data[6], "text-to-video")
        self.assertLessEqual(z.seconds(), 120)
        self.assertGreaterEqual(data[7], 5)
        for url in ("https://bad.example/x", z.HOST+".example/x", "file:///foo", z.HOST+"/other"):
            with self.assertRaises(ValueError):
                z.file_url(url)

    def test_no_resend_if_unknown(self):
        with patch.object(z, "probe", return_value={}), patch.object(
                z, "submit", side_effect=TimeoutError) as post:
            with self.assertRaises(TimeoutError):
                z.run(self.root, "submit")
            self.assertEqual(z.run(self.root, "submit")["state"], "reconcile")
            self.assertEqual(z.run(self.root, "resume")["state"], "reconcile")
            self.assertEqual(post.call_count, 1)

    def test_no_call_on_drift(self):
        with patch.object(z, "get_json", return_value={"sha": "changed"}), patch.object(z, "submit") as post:
            with self.assertRaises(ValueError):
                z.run(self.root, "submit")
            post.assert_not_called()
            self.assertFalse(self.root.exists())
