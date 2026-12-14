"""Local evidence for the host's visual review. No scores substituting for approval."""
from fractions import Fraction
import subprocess
import tempfile
from pathlib import Path

from scripts import director as d, media, router


def sheet(folder, token, path, start, stop):
    """Every frame in reading order; last sheet may have unused black cells."""
    cache = d.local(folder, "frames/" + token)
    if not cache.exists():
        cache.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
            media.ff([*media.source(path), "-an", "-vf",
                      f"trim=start_frame={start}:end_frame={stop},"
                      "scale=320:180:force_original_aspect_ratio=decrease,"
                      "pad=320:180:(ow-iw)/2:(oh-ih)/2,tile=4x4:padding=2",
                      "-fps_mode", "passthrough", "-q:v", "2", "grid%03d.jpg"], cwd=tmp)
            Path(tmp).rename(cache)
    grids = [d.local(cache, f"grid{i+1:03d}.jpg") for i in range((stop-start+15)//16)]
    d.need(all(g.is_file() and g.stat().st_size for g in grids), "missing review grid")
    return grids


def inspect(folder, path, node, previous):
    meta = media.probe(path)
    first, stop = node.get("start", 0), node.get("stop", meta["frames"])
    d.need(type(first) is type(stop) is int and 0 <= first < stop <= meta["frames"]
           and stop-first <= 600 and meta["sync"], "inspect long or invalid shot separately")
    clip = f"trim=start_frame={first}:end_frame={stop}"
    raw = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-nostdin", *media.source(path),
                          "-an", "-vf", clip + ",scale=64:36,format=gray",
                          "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
                         timeout=120, check=True, capture_output=True).stdout
    size = 64*36
    d.need(len(raw) == (stop-first)*size, "decoded frame count")
    changes = [sum(abs(a-b) for a, b in zip(raw[i-size:i], raw[i:i+size]))/size
               for i in range(size, len(raw), size)]
    still = False
    if changes and not any(changes):
        hashes = media.ff([*media.source(path), "-map", "0:v:0", "-vf", clip,
                           "-fps_mode", "passthrough", "-f", "framehash", "-"])
        values = [row.rsplit(",", 1)[-1].strip() for row in hashes.splitlines()
                  if row and not row.startswith("#")]
        d.need(len(values) == stop-first, "missing frame hash")
        still = len(set(values)) == 1
    digest = d.sha(path)
    key = router.digest([digest, node, first, stop, previous])
    grids = sheet(folder, key, path, first, stop)
    token = router.digest([key, [d.sha(grid) for grid in grids]])
    d.need(d.sha(path) == digest, "source changed during screening")
    return dict(token=token, file=str(path), sha256=digest, sheets=list(map(str, grids)),
                previous=previous, frames=[first, stop], fps=str(Fraction(meta["fps"])),
                still=still, peak_change=round(max(changes, default=0), 6),
                inspect_subtle_motion=max(changes, default=0) < 0.1,
                action=node["action"], entry=node["entry"], exit=node["exit"])
