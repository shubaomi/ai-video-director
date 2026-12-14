"""Run the CLI without sibling Skills, repo paths, user-site packages or credentials."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


class Standalone(unittest.TestCase):
    def test_offline_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp)
            scripts = wd/"standalone"/"scripts"
            shutil.copytree(Path(__file__).resolve().parents[1]/"scripts",scripts)
            project = wd/"短片 测试"
            env = {k:os.environ[k] for k in ("SystemRoot","PATH","TEMP","TMP","WINDIR")
                   if k in os.environ}
            def cli(*args,code=0):
                p = subprocess.run([sys.executable,"-B","-S","-X","utf8",
                                    scripts/"director.py",project,*args],cwd=wd,env=env,
                                   capture_output=True,encoding="utf8",timeout=60)
                self.assertEqual(p.returncode,code,p.stderr)
                return json.loads(p.stderr if code else p.stdout)
            self.assertEqual(cli("init","pine")["state"],"planned")
            cli("init","pine",code=2)
            src = wd/"松果.mp4"
            subprocess.run(["ffmpeg","-v","error","-n","-f","lavfi","-i",
                            "testsrc2=size=320x180:rate=24:duration=1","-c:v","libx264",src],
                           cwd=wd,env=env,check=True,timeout=60)
            info = cli("import",src,"--rights","owned")
            src.unlink()
            config = project/"project.json"
            p = json.loads(config.read_text(encoding="utf8"))
            p["brief"].update(width=320,height=180,frames=24,required=["roll"])
            config.write_text(json.dumps(p),encoding="utf8")
            cli("plan")
            shots = dict(schema_version=1,shots=[dict(shot_id="S1",scene_id="table",
                asset=info,cast="pine:1",model="test:1",entry="left",exit="right",
                beats=["roll"],action=dict(intent="roll",anticipation="wind",gaze="edge",
                contact="table",weight="down",reaction="wobble",settle="stop"),
                review="selected",evidence="synthetic fixture")])
            (project/"shots.json").write_text(json.dumps(shots),encoding="utf8")
            shots["shots"][0]["selection"] = cli("plan")["selection_keys"]["S1"]
            (project/"shots.json").write_text(json.dumps(shots),encoding="utf8")
            self.assertEqual(cli("plan")["route"],"direct")
            self.assertEqual(cli("build")["sha256"],info["sha256"])
            self.assertEqual(cli("deliver",code=2)["state"],"blocked")
            self.assertFalse((project/"deliveries").exists())
            sim = dict(schema_version=1,request=dict(project="pine",shot="S2",scene="road",
                version="1",assets=[],prompt="fictional pinecone",mode="t2v",seconds=5,
                resolution="720p",region="lab",sound=False,allow=["alpha"],
                rights="licensed",external=False),providers=[dict(name="alpha",
                units=5,expires=int(time.time())+900,hard_stop=True,fault="timeout")])
            (project/"simulation.json").write_text(json.dumps(sim),encoding="utf8")
            self.assertEqual(cli("route")["state"],"dry_run")
            self.assertFalse((project/".local").exists())
            first = cli("route","--simulate")
            second = cli("route","--simulate")
            self.assertEqual(first["state"],"reconcile")
            self.assertEqual(second["request"],first["request"])
            self.assertEqual(second["state"],"reconcile")
