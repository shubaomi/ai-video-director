import json
import subprocess
import sys
import unittest
from pathlib import Path

from scripts.motion_path import MotionPath


class MotionPathTests(unittest.TestCase):
    def test_same_object_keeps_velocity_across_cut(self):
        path = MotionPath([(0, .1, .5, 1), (20, .5, .5, 1.5), (40, .9, .5, 2)])
        self.assertEqual(path.pose(20), (.5, .5, 1.5))
        self.assertLess(path.pose(19)[0], .49)
        self.assertAlmostEqual(.5 - path.pose(19)[0], path.pose(21)[0] - .5)
        self.assertEqual(path.pose(100), (.9, .5, 2))

    def test_hold_and_scrub_are_deterministic(self):
        path = MotionPath([(4, .2, .3, 1), (9, .6, .8, 2), (18, .6, .8, 2), (31, .7, .1, 1)])
        forward = [path.pose(i) for i in range(32)]
        self.assertEqual(forward[:5], [(.2, .3, 1)] * 5)
        self.assertEqual(forward[9:19], [(.6, .8, 2)] * 10)
        self.assertEqual([path.pose(i) for i in reversed(range(32))], forward[::-1])

    def test_uneven_intervals_and_reversals_stay_bounded(self):
        keys = [(0, .8, .5, 1), (2, .1, .4, 5), (126, 0, .7, 5), (130, .9, 1, .1)]
        path = MotionPath(keys)
        for a, b in zip(keys, keys[1:]):
            for f in range(a[0], b[0] + 1):
                for v, x, y in zip(path.pose(f), a[1:], b[1:]):
                    self.assertTrue(min(x, y) <= v <= max(x, y))

    def test_reject_bad_timing_and_invalid_geometry(self):
        start = (0, .2, .2, 1)
        for key in (start, (1.5, .3, .3, 1), (1, .5, .5, 0), (3, 2, .5, 1),
                    (4, .5, float("nan"), 1), (7, .1, .2, float("inf"))):
            with self.assertRaises(ValueError):
                MotionPath([start, key])

    def test_cli_samples_absolute_cut(self):
        script = Path(__file__).parents[1] / "scripts" / "motion_path.py"
        out = subprocess.check_output([sys.executable, "-B", str(script),
            "--key", "12", ".1", ".2", "1", "--key", "24", ".7", ".6", "2",
            "--cut", "20"])
        self.assertEqual([row["frame"] for row in json.loads(out)], [19, 20, 21])
