"""Offline rendering uses pixels, never executable project instructions."""
import io
import json
import tempfile
import unittest
from pathlib import Path

from scripts import director, frames, media


class Frames(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"project"
        director.init(self.root, "art")
        self.project = director.read(self.root, "project.json")
        self.b = self.project["brief"]
        self.b.update(width=96, height=64, frames=12, required=["wave"], audio="mute")
        self.data = b"".join(bytes([12,i*20,200])*96*64 for i in range(12))

    def run_clip(self, data, name="wave", sound=None):
        (self.root/"project.json").write_text(json.dumps(self.project),encoding="utf8")
        return frames.render(self.root, name, "rgb24", io.BytesIO(data), sound)

    def test_silent_and_immutable(self):
        path = self.run_clip(self.data)
        self.assertFalse(media.audit(path,self.b)["audio"])
        digest = director.sha(path)
        with self.assertRaises(FileExistsError):
            self.run_clip(self.data[::-1])
        self.assertEqual(director.sha(path),digest)

    def test_bad_stream(self):
        for data in [b"", self.data[:-1], self.data+b"x"]:
            with self.assertRaises(ValueError):
                self.run_clip(data)
        with self.assertRaises(ValueError):
            self.run_clip(self.data, "../not-a-cut")
        self.assertFalse(list(self.root.rglob("*.mp4")))

    def test_local_sound(self):
        path = self.root/"music.wav"
        media.ff(["-f","lavfi","-i","sine=duration=1",path])
        ref = director.ingest(self.root,path,"owned")
        self.b["audio"] = "keep"
        with self.assertRaises(ValueError):
            self.run_clip(self.data,sound=ref["sha256"])
        self.project["references"] = [ref]
        out = self.run_clip(self.data,sound=ref["sha256"])
        self.assertTrue(media.audit(out,self.b)["audio"])
        self.b["frames"] = 48
        with self.assertRaises(ValueError):
            self.run_clip(self.data*4,"short",ref["sha256"])
        self.assertFalse((out.parent/"short.mp4").exists())
