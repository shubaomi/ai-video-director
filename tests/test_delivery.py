import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from scripts import director as d
from scripts import media as m


def put(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")


def approve(path, receipt, decision="approved"):
    # Only synthetic fixtures. Never imported by the runtime.
    put(path/"review.json", dict(schema_version=1, decision=decision,
        fingerprint=receipt["fingerprint"], sha256=receipt["sha256"],
        evidence="synthetic test fixture only", reviewer="fixture",
        checks={k:True for k in d.CHECKS}))


class Movies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        for i, color in enumerate(["red","green","blue"]):
            m.ff(["-f","lavfi","-i",f"color=c={color}:size=320x180:rate=24:duration=1",
                  "-f","lavfi","-i","sine=frequency=310:duration=1:sample_rate=48000",
                  "-c:v","libx264","-c:a","aac","-pix_fmt","yuv420p",cls.base/f"{i}.mp4"])
        m.ff(["-f","lavfi","-i","sine=frequency=700:duration=4:sample_rate=48000",
              cls.base/"tone.wav"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.root = self.base / self._testMethodName
        d.init(self.root,"fixture")
        self.project = d.read(self.root,"project.json")
        self.b = self.project["brief"]
        self.b.update(width=320,height=180,fps="24/1",frames=24,required=["arrival"])
        self.shots = []
        self.add(0)
        self.save()

    def add(self, i):
        src = d.ingest(self.root,self.base/f"{i}.mp4","owned")
        self.shots.append(dict(shot_id=f"s{i}",scene_id="a",asset=src,model="fixture:1",
            cast="original:v1", beats=["arrival"],entry="ready",exit="ready",
            action={k:"test action" for k in d.ACT}, review="selected", evidence="fixture"))
        self.shots[-1]["selection"] = d.selection_key(self.shots[-1])

    def save(self):
        put(self.root/"project.json", self.project)
        put(self.root/"shots.json",dict(schema_version=1,shots=self.shots))

    def plan(self):
        self.save()
        return d.plan(self.root)

    def build(self):
        self.save()
        return d.build(self.root)

    def track(self):
        self.b.update(audio="music",track=d.ingest(self.root,self.base/"tone.wav","owned"))

    def test_artwork_guidance(self):
        shot = self.shots[0]
        for color,ext in (("pink","webp"),("white","jpg"),("green","png")):
            path = self.base/f"{color}.{ext}"
            m.ff(["-f","lavfi","-i",f"color=c={color}:size=64x32","-frames:v","1",path])
            self.project["references"].append(d.ingest(self.root,path,"owned"))
        a,b,c = (r["sha256"] for r in self.project["references"])
        shot.update(motion_required=True,local_design=dict(focus="performance",
                    why="original art",check="track contact",art={"first":a,"last":b}))
        shot["selection"] = d.selection_key(shot)
        self.assertFalse(self.plan().get("pending"))
        shot["local_design"]["art"] = {"first":b,"last":a}
        self.assertIn("s0",self.plan()["pending"])
        shot["local_design"]["art"] = {"reference":c}
        self.assertIn("s0",self.plan()["pending"])
        for bad in ({},{"last":b},{"first":"no-such-art"},{"first":shot["asset"]["sha256"]},
                    {"first":a,"url":"example"},{"first":[]}, {"last":a,"reference":b}):
            shot["local_design"]["art"] = bad
            with self.assertRaisesRegex(ValueError,"artwork"):
                self.plan()
        bad_image = self.base/"empty.webp"
        bad_image.write_bytes(b"broken image")
        broken = d.ingest(self.root,bad_image,"owned")
        self.project["references"].append(broken)
        shot["local_design"]["art"] = {"first":broken["sha256"]}
        with self.assertRaises(ValueError):
            self.plan()
        shot["local_design"]["art"] = {"first":a}
        shot.pop("asset")
        self.assertEqual(self.plan()["create_local"],["s0"])
        d.asset(self.root,self.project["references"][0]).write_bytes(b"altered")
        with self.assertRaisesRegex(ValueError,"altered"):
            self.plan()

    def test_T01_direct(self):
        r = self.build()
        self.assertEqual(r["route"],"direct")
        self.assertEqual(r["sha256"],d.sha(self.base/"0.mp4"))
        with self.assertRaises(ValueError):
            d.deliver(self.root)
        approve(self.root,r)
        result = d.deliver(self.root)
        self.assertEqual(result["state"],"delivered")
        self.assertEqual(result["sha256"],r["sha256"])
        self.assertFalse((self.root/result["path"]).with_name("timeline.json").exists())

    def test_T02_missing(self):
        self.b.update(frames=2160, required=["arrival","resolution"])
        p = self.plan()
        self.assertEqual(p["route"],"incomplete")
        self.assertIn("resolution",p["missing"])
        with self.assertRaises(ValueError):
            d.build(self.root)

    def test_T03_replace(self):
        self.track()
        r = self.build()
        self.assertEqual(r["route"],"remux")
        self.assertEqual(m.signature(self.base/"0.mp4"),m.signature(self.root/r["path"]))
        self.assertNotEqual(m.stream_hash(self.base/"0.mp4","0:a:0"),
                            m.stream_hash(self.root/r["path"],"0:a:0"))

    def test_T04_three_and_end(self):
        self.add(1)
        self.add(2)
        self.track()
        self.b.update(frames=72,end_text="给所有点灯的人。",end_frames=20,
                      captions=[dict(start=1,end=20,text="灯亮了")])
        r = self.build()
        self.assertEqual(r["route"],"assemble")
        out = self.root/r["path"]
        self.assertEqual(m.probe(out)["frames"],72)
        self.assertIn("给所有点灯的人。",out.with_name("text.srt").read_text(encoding="utf8"))
        self.assertTrue(out.with_name("timeline.json").exists())
        def crop(t):
            return subprocess.check_output(["ffmpeg","-v","error","-ss",str(t),"-i",out,
                "-vf","crop=320:85:0:94,format=gray","-frames:v","1","-f","rawvideo","-"])
        self.assertLess(max(crop(2.05)),100)
        self.assertGreater(max(crop(2.65)),180)

    def test_soft_captions(self):
        self.b.update(subtitle_mode="soft",captions=[dict(start=0,end=22,text="灯亮了")])
        r = self.build()
        out = self.root/r["path"]
        self.assertEqual(m.signature(out),m.signature(self.base/"0.mp4"))
        self.assertIn("灯亮了",m.ff(["-i",out,"-map","0:s","-f","srt","-"]))

    def test_concat_no_reencode(self):
        self.add(1)
        self.b.update(frames=48,audio="mute")
        r = self.build()
        self.assertEqual(r["strategy"],"concat_copy")
        self.assertFalse(r["technical"]["audio"])

    def test_mix_and_trim(self):
        self.add(1)
        self.track()
        self.shots[0].update(start=3,stop=15)
        self.shots[0]["selection"] = d.selection_key(self.shots[0])
        self.b.update(frames=36,audio="mix")
        r = self.build()
        self.assertEqual(r["strategy"],"render")
        self.assertTrue(r["technical"]["audio"])

    def test_compatible_original_audio_join(self):
        self.add(1)
        self.b.update(frames=48)
        result = self.build()
        self.assertTrue(result["technical"]["audio"])
        self.assertEqual(result["strategy"],"concat_copy")
        videos = [self.base/"0.mp4",self.base/"1.mp4"]
        self.assertEqual([p[3] for p in m.packets(self.root/result["path"])],
                         [p[3] for v in videos for p in m.packets(v)])

    def test_version_binding(self):
        r = self.build()
        approve(self.root,r)
        self.shots[0]["exit"]="other"
        self.save()
        self.assertNotEqual(self.build()["fingerprint"],r["fingerprint"])
        with self.assertRaises(ValueError):
            d.deliver(self.root)

    def test_import_repeat(self):
        self.assertEqual(d.ingest(self.root,self.base/"0.mp4","owned"),self.shots[0]["asset"])
        self.assertEqual(len(list((self.root/"source").glob("*.mp4"))),1)

    def test_overlap_rejected(self):
        self.b.update(end_text="终",end_frames=8,captions=[dict(start=0,end=18,text="灯")])
        with self.assertRaises(ValueError):
            self.build()

    def test_wrong_model(self):
        self.add(1)
        self.shots[1]["model"]="other:2"
        with self.assertRaises(ValueError):
            self.plan()

    def test_unexplained_join(self):
        self.add(1)
        self.b["frames"] = 48
        self.shots[1]["entry"] = "new state"
        self.assertEqual(self.plan()["joins_to_check"], [["s0", "s1"]])
        with self.assertRaises(ValueError):
            d.build(self.root)
        self.shots[1]["cut_reason"] = "Time jump after the fade"
        self.assertEqual(self.plan()["route"], "assemble")

    def test_candidate_cannot_promote_shot_to_master(self):
        self.b.update(deliverable="shot")
        r = self.build()
        approve(self.root, r)
        put((self.root / r["path"]).with_name("candidate.json"), dict(r, kind="master"))
        with self.assertRaises(ValueError):
            d.deliver(self.root)

    def test_T05_reject(self):
        r = self.build()
        approve(self.root,r,"rejected")
        self.assertEqual(d.plan(self.root)["route"],"needs_revision")
        with self.assertRaises(ValueError):
            d.deliver(self.root)

    def test_T11_shot(self):
        self.b.update(deliverable="shot",timeline_owner="editor",purpose="cutaway",
                      safe_area="center",insert_at=240)
        r = self.build()
        approve(self.root,r)
        result = d.deliver(self.root)
        self.assertEqual(result["kind"],"shot")
        handoff = (self.root/result["path"]).with_name("edit-handoff.json")
        saved = d.read(self.root,handoff.relative_to(self.root).as_posix())
        self.assertEqual(d.deliver(self.root)["sha256"],result["sha256"])
        put(handoff,dict(saved,start=0))
        with self.assertRaisesRegex(ValueError,"handoff"):
            d.deliver(self.root)
        handoff.unlink()
        with self.assertRaisesRegex(ValueError,"handoff"):
            d.deliver(self.root)
        self.assertFalse(handoff.exists())

    def test_T12_package(self):
        r = self.build()
        approve(self.root,r)
        delivered = d.deliver(self.root)
        with patch.object(m,"probe",side_effect=AssertionError("probed source")), \
             patch.object(d,"deliver",side_effect=AssertionError("writable route")):
            self.assertEqual(d.package(self.root)["route"],"package_only")
        self.assertEqual(d.sha(self.root/delivered["path"]),r["sha256"])
        self.b["required"] = ["new ending"]
        self.save()
        with self.assertRaises(ValueError):
            d.package(self.root)

    def test_reuse_requires_consistent_approval_and_master(self):
        r = self.build()
        approve(self.root,r)
        saved = d.deliver(self.root)
        master = self.root/saved["path"]
        receipt = master.with_name("delivery.json")
        saved = d.read(self.root,receipt.relative_to(self.root).as_posix())
        put(receipt,dict(saved,review=dict(saved["review"],decision="rejected")))
        for reuse in (d.deliver,d.package):
            with self.assertRaises(ValueError):
                reuse(self.root)
        put(receipt,saved)
        approve(self.root,r,"rejected")
        with self.assertRaises(ValueError):
            d.package(self.root)
        approve(self.root,r)
        master.write_bytes(b"replacement")
        with self.assertRaises(ValueError):
            d.package(self.root)

    def test_source_offset_before_retiming(self):
        meta = m.probe(self.root/self.shots[0]["asset"]["path"])
        self.shots[0].update(start=6,stop=18)
        self.shots[0]["selection"] = d.selection_key(self.shots[0])
        self.b["frames"] = 12
        self.track()
        for mode in ("mix","keep"):
            self.b["audio"] = mode
            if mode=="keep":
                self.b.pop("track")
            with patch.object(m,"probe",side_effect=lambda path, sound=False:
                              4.0 if sound else dict(meta,audio_start=.25)):
                with self.assertRaisesRegex(ValueError,"offset"):
                    self.plan()
        with patch.object(m,"probe",return_value=dict(meta,audio_start=.01)):
            self.assertEqual(self.plan()["strategy"],"render")
        self.b["audio"] = "mute"
        with patch.object(m,"probe",return_value=dict(meta,audio_start=.25)):
            self.assertEqual(self.plan()["strategy"],"render")

    def test_T13_review(self):
        self.shots[0]["review"]="received"
        self.assertEqual(self.plan()["route"],"review")
        self.assertEqual(self.shots[0]["asset"]["origin"],"local_import")

    def test_T14_revise(self):
        self.add(1)
        self.add(2)
        self.b["frames"]=72
        r = self.build()
        approve(self.root,r)
        d.deliver(self.root)
        self.shots[1]["asset"]=self.shots[0]["asset"]
        self.assertEqual(self.plan()["pending"], ["s1"])
        with self.assertRaises(ValueError):
            d.build(self.root)
        self.shots[1]["selection"] = self.plan()["selection_keys"]["s1"]
        self.assertEqual(self.plan()["revision"]["joins"],[["s0","s1"],["s1","s2"]])
        self.assertTrue((self.root/r["path"]).exists())
        self.build()
        with self.assertRaises(ValueError):
            d.deliver(self.root)

    def test_T15_handoff(self):
        r = self.build()
        approve(self.root,r)
        d.deliver(self.root)
        self.assertEqual(d.handoff(self.root, "alternate cut")["route"],"optional_handoff")
        (self.root/self.shots[0]["asset"]["path"]).write_bytes(b"changed")
        self.assertEqual(d.package(self.root)["route"],"package_only")
        with self.assertRaisesRegex(ValueError,"altered asset"):
            d.handoff(self.root,"another cut")
        self.assertEqual(len(list((self.root/"handoffs").iterdir())),1)

    def test_alignment_preserves_small_relative_offsets(self):
        for delta in (-.04,.04):
            with self.subTest(delta=delta):
                aligned = m.aligned_audio(0,dict(audio_start=1+delta,start=1))
                # A short impulse at source 300 ms should land at 50 ms + delta
                # after a 250 ms trim. Check decoded samples, not container length.
                output = subprocess.check_output([
                    "ffmpeg","-v","error","-f","lavfi","-i",
                    "aevalsrc=if(between(t\\,0.30\\,0.31)\\,0.5\\,0):s=48000:d=0.5",
                    "-filter_complex",aligned+",atrim=start=0.25,asetpts=PTS-STARTPTS",
                    "-f","s16le","-",
                ])
                onset = next(i for i in range(0,len(output),2) if output[i+1]>16)
                self.assertAlmostEqual(onset/96000,.05+delta,delta=.001)

    def test_half_frame_rounding(self):
        path = self.base / "half.mp4"
        m.ff(["-f","lavfi","-i","color=c=green:size=320x180:rate=16",
              "-frames:v","79","-c:v","libx264",path])
        self.add(1)
        for node in self.shots:
            node["asset"] = d.ingest(self.root,path,"owned")
            node["selection"] = d.selection_key(node)
        self.b.update(frames=238,audio="mute")
        self.assertEqual(self.build()["technical"]["frames"],238)

    def test_trim_needs_review(self):
        self.shots[0].update(start=2,stop=22)
        self.b.update(frames=20)
        self.assertEqual(self.plan()["pending"], ["s0"])

    def test_reject_unsafe(self):
        for path in ["../outside","C:/file","//host/share","https://host/test","a:b"]:
            with self.assertRaises(ValueError):
                d.local(self.root,path)
        self.project["schema_version"]=2
        with self.assertRaises(ValueError):
            self.plan()

    def test_tamper(self):
        r = self.build()
        approve(self.root,r)
        (self.root/r["path"]).write_bytes(b"broken")
        with self.assertRaises(ValueError):
            d.deliver(self.root)
