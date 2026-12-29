"""Sample a persistent graphic's pose on the master frame clock across cuts."""

import argparse
import json
import math
from bisect import bisect_right


def _tangents(frames, values):
    """Rest at holds and turns; carry the slower adjacent speed through a cue."""
    slopes = [(b - a) / (end - start) for a, b, start, end in
              zip(values, values[1:], frames, frames[1:])]
    middle = [math.copysign(min(abs(a), abs(b)), a) if a * b > 0 else 0.0
              for a, b in zip(slopes, slopes[1:])]
    return (0.0, *middle, 0.0)


class MotionPath:
    """Keys: (absolute frame, normalized center x, normalized center y, relative scale)."""

    def __init__(self, keys):
        keys = [tuple(key) for key in keys]
        if len(keys) < 2 or any(len(key) != 4 for key in keys):
            raise ValueError("provide at least two FRAME X Y SCALE keys")
        for frame, x, y, scale in keys:
            if type(frame) is not int or frame < 0:
                raise ValueError("frame must be a nonnegative integer")
            if not all(type(v) in (float, int) and math.isfinite(v) for v in (x, y, scale)):
                raise ValueError("pose must have finite coordinates and scale")
            if not (0 <= x <= 1 and 0 <= y <= 1 and scale > 0):
                raise ValueError("centers must be normalized and scale positive")
        self.frames = tuple(key[0] for key in keys)
        if any(a >= b for a, b in zip(self.frames, self.frames[1:])):
            raise ValueError("key frames must increase strictly")
        self.poses = tuple(key[1:] for key in keys)
        self.slopes = tuple(_tangents(self.frames, axis) for axis in zip(*self.poses))

    def pose(self, frame):
        """Seek independently; cubic interpolation is bounded on each axis."""
        if type(frame) is not int or frame < 0:
            raise ValueError("expected a nonnegative integer frame")
        i = bisect_right(self.frames, frame) - 1
        if i < 0:
            return self.poses[0]
        if i == len(self.frames) - 1 or frame == self.frames[i]:
            return self.poses[i]
        duration = self.frames[i + 1] - self.frames[i]
        t = (frame - self.frames[i]) / duration
        pose = []
        for a, b, slope in zip(self.poses[i], self.poses[i + 1], self.slopes):
            travel = (b - a) * t * t * (3 - 2 * t)
            carry = duration * t * (1 - t) * ((1 - t) * slope[i] - t * slope[i + 1])
            pose.append(min(max(a, b), max(min(a, b), a + travel + carry)))
        return tuple(pose)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--key", nargs=4, action="append", required=True,
                     metavar=("FRAME", "X", "Y", "SCALE"),
                     help="absolute frame, normalized center and relative scale; repeat in order")
    cli.add_argument("--cut", type=int, action="append", required=True,
                     help="first master frame of the next shot")
    args = cli.parse_args()
    try:
        path = MotionPath([(int(f), float(x), float(y), float(s)) for f, x, y, s in args.key])
        if any(c <= path.frames[0] or c > path.frames[-1] for c in args.cut):
            raise ValueError("cut must follow the first key and not exceed the last key")
        samples = sorted({c + delta for c in args.cut for delta in (-1, 0, 1)})
        print(json.dumps([{"frame": f, "pose": path.pose(f)} for f in samples]))
    except (ValueError, OverflowError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    main()
