"""Anonymous ZeroGPU transport. This CLI only runs the fixed synthetic canary."""
import argparse
from dataclasses import dataclass
import json
import re
import secrets
import time
import urllib.request
from pathlib import Path

if __package__:
    from . import director as d, media, router
else:
    import director as d
    import media
    import router

SPACE = "DeepRat/LTX-Video-ZeroGPU-Optimized"
HOST = "https://deeprat-ltx-video-zerogpu-optimized.hf.space"
REV = "f7f42a8f8f64ac015c0cab02ca2b576ede1a8d09"
MODEL = "LTX-Video-0.9.8-13B-distilled"
FIELDS = ("prompt negative_prompt input_image_filepath input_video_filepath height_ui "
          "width_ui mode duration_ui ui_frames_to_use seed_ui randomize_seed "
          "ui_guidance_scale improve_texture_flag slow_motion_flag").split()


@dataclass(frozen=True)
class Deployment:
    space: str
    host: str
    revision: str
    model: str
    fields: list
    endpoint: str
    index: int
    size: tuple


LTX = Deployment(SPACE, HOST, REV, MODEL, FIELDS, "text_to_video", 6, (384, 640))
WAN = Deployment("Upsampler/wan-2-2-14b-text-to-video",
                 "https://upsampler-wan-2-2-14b-text-to-video.hf.space",
                 "78888adcd3b5ef047df3d562f0471e6a68c500e4",
                 "Wan2.2-T2V-A14B-Diffusers+Lightx2v",
                 ("prompt aspect_ratio steps negative_prompt duration_seconds "
                  "guidance_scale guidance_scale_2 seed randomize_seed").split(),
                 "generate_video", 0, (480, 832))


def payload(model=LTX):
    if model == WAN:
        prompt, avoid = payload(LTX)[:2]
        return [prompt, "16:9 (832x480)", 4, avoid, 5, 1, 1, 42, False]
    return [
        "One continuous medium two-shot in a warmly lit woodland kitchen, exquisite 3D "
        "fairytale character animation. A small white rabbit in a green apron on the left "
        "hands one heavy blue ceramic bowl to a russet fox in a yellow scarf on the right. "
        "The rabbit leans forward and extends the bowl with both paws. The fox looks down "
        "and slides both paws under the bowl. For a moment they hold it together. The fox's "
        "arms dip under its weight before the rabbit lets go and draws empty paws back. "
        "The fox hugs the bowl and looks up at the rabbit with a grateful smile. "
        "Both faces and all paws clearly visible, fluid natural movement, fixed camera.",
        "cuts, camera movement, static picture, extra limbs, duplicate bowls, floating objects, "
        "morphing, flicker, dialogue, text, subtitles",
        None, None, 384, 640, "text-to-video", 5.1, 9, 42, False, 1, False, False]


def seconds(model=LTX):
    if model == WAN:
        return int(10 + 4 * 15 * (480 / 624) ** 1.5)
    # get_duration at pinned Space revision, 30 fps, single pass, default GPU.
    h, w, _, duration = payload()[4:8]
    return int((int(duration * 30) * .4 * (1 + h*w*.3/1_000_000) + 10) * 1.15)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("redirect blocked")


def request(url, body=None):
    d.need(any(url == "https://huggingface.co/api/spaces/" + m.space
               or url.startswith(m.host + "/") for m in (LTX, WAN)), "unexpected host")
    if body is not None:
        d.need(url in (m.host + "/gradio_api/queue/join" for m in (LTX, WAN)), "invalid submission")
    # No HF SDK, user account, cookies, netrc, token or per-user billing header.
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return urllib.request.build_opener(NoRedirect()).open(req, timeout=150)


def get_json(url, body=None):
    with request(url, body) as response:
        return json.loads(response.read(4_000_000))


def probe(model=LTX):
    info = get_json("https://huggingface.co/api/spaces/" + model.space)
    runtime = info.get("runtime", {})
    d.need(info.get("sha") == model.revision == runtime.get("sha") and info.get("host") == model.host
           and info.get("private") is False and runtime.get("stage") == "RUNNING"
           and runtime.get("hardware", {}).get("current") == "zero-a10g",
           "unverified deployment")
    spec = get_json(model.host + "/gradio_api/info")["named_endpoints"]["/" + model.endpoint]
    d.need([p["parameter_name"] for p in spec["parameters"]] == model.fields, "signature drift")
    config = get_json(model.host + "/config")
    rows = [a for a in config["dependencies"] if a.get("api_name") == model.endpoint]
    d.need(config["protocol"] == "sse_v3" and len(rows) == 1 and rows[0]["id"] == model.index
           and rows[0]["queue"] is True and 0 < seconds(model) <= 120, "queue drift")
    return dict(stage="running", model=model.model, revision=model.revision, anonymous_cap_s=120,
                reservation_s=seconds(model), remaining_s=None, admission="server_only", cash_limit=0)


def shot_payload(prompt):
    data = payload(WAN)
    data[0] = prompt
    data[3] = "unintended cuts, compression artifacts, temporal flicker, distortion, watermarks"
    return data


def submit(session, model=LTX, *, prompt=None):
    d.need(prompt is None or model == WAN, "unsupported deployment")
    data = payload(model) if prompt is None else shot_payload(prompt)
    result = get_json(model.host + "/gradio_api/queue/join", {"data": data, "fn_index": model.index,
                                             "session_hash": session})
    event = result["event_id"]
    d.need(re.fullmatch("[a-f0-9]{16,64}", event), "unknown event")
    return event


def file_url(url, model=LTX):
    d.need(isinstance(url, str) and url.startswith(model.host + "/gradio_api/file=") and ".." not in url
           and re.fullmatch(r"[/a-zA-Z0-9_.-]+\.mp4", url.split("=", 1)[1]),
           "untrusted result path")
    return url

def status(session, event, model=LTX):
    d.need(re.fullmatch("[a-f0-9]{32}", session), "invalid session")
    deadline = time.monotonic() + 300
    with request(model.host + "/gradio_api/queue/data?session_hash=" + session) as stream:
        while time.monotonic() < deadline:
            line = stream.readline(262144)
            if not line:
                break
            if not line.startswith(b"data:"):
                continue
            item = json.loads(line[5:])
            if item.get("event_id") != event or item.get("msg") != "process_completed":
                continue
            result = item["output"]
            if item.get("success") is False:
                err = str(result.get("error", "")).lower()
                reason = next((x for x in ("quota", "rate limit", "sign in", "timeout",
                                          "gpu", "queue") if x in err), "service_error")
                hints = re.findall(r"\b\d+(?:\.\d+)?\s*(?:seconds?|minutes?|hours?|s|h|m)\b", err)
                return {"state": "failed", "reason": reason, "time_hints": hints[:5],
                        "error_present": bool(result.get("error")), "error_digest": router.digest(err)}
            d.need(item.get("success") is True, "uncertain result")
            record = result["data"][0]
            return {"state": "ready", "url": file_url(record.get("video", record)["url"], model)}
    return {"state": "reconcile"}


def fetch(root, url, model=LTX, *, name="bowl.mp4"):
    path = d.local(root, name)
    with request(file_url(url, model)) as response:
        limit = 32 * 1024 * 1024
        raw = response.read(limit+1)
        d.need(len(raw) <= limit and raw[4:8] == b"ftyp", "unexpected file")
    if not path.exists():
        with path.open("xb") as dest:
            dest.write(raw)
    d.need(path.read_bytes() == raw, "different existing file")
    meta = media.probe(path)
    d.need(5 <= meta["duration"] <= 10 and not meta["audio"] and meta["sync"]
           and (meta["height"], meta["width"]) == model.size, "inspect output")
    media.ff([*media.source(path), "-f", "null", "-"])
    return dict(state="received", sha256=d.sha(path), media=meta, file=path.name,
                performance="unreviewed", publication=False)


def fingerprint(model):
    return router.digest(["bowl01", model.model, model.revision, payload(model)])


def run(root, action="dry", model=LTX):
    d.need(model in (WAN, LTX), "unknown service")
    key = fingerprint(model)
    if action == "dry":
        return dict(state="dry_run", request=key, data=payload(model), gpu_s=seconds(model))
    if action == "probe":
        return probe(model)
    d.need(action in ("submit", "resume"), "unknown mode")
    d.need(not root.is_symlink() and not root.is_junction()
           and not root.resolve().is_relative_to(Path(__file__).resolve().parents[1]), "isolated output required")
    if model == WAN:
        prior = d.read(root, "result.json")
        d.need(prior["state"] == "failed" and prior["request"] == fingerprint(LTX),
               "never switch on pending or received")
        d.need(all(d.read(root, name)["request"] == prior["request"]
                   for name in ("pending.json", "event.json")), "missing prior order")
        root = d.local(root, "wan")
    if not root.exists():
        d.need(action == "submit", "nothing to resume")
        cap = probe(model)
        root.mkdir(parents=True, exist_ok=False)
        session = secrets.token_hex(16)
        d.write(root/"pending.json", request=key, session=session, created=time.time(),
                scope="synthetic_only", service=cap)
        event = submit(session, model)
        d.write(root/"event.json", request=key, event=event)
    return recover(root, key, model)


def recover(root, key, model, name="bowl.mp4"):
    """Read or reconcile one order. There is deliberately no POST here."""
    order = d.read(root, "pending.json")
    d.need(order["request"] == key, "different order")
    if not d.local(root, "event.json").exists():
        return dict(state="reconcile", request=key)
    record = d.read(root, "event.json")
    d.need(record["request"] == key, "different event")
    if not d.local(root, "result.json").exists():
        result = status(order["session"], record["event"], model)
        if result["state"] == "reconcile":
            return result
        d.write(root/"result.json", request=key, **result)
    result = d.read(root, "result.json")
    d.need(result["request"] == key, "different result")
    if result["state"] == "failed":
        return result
    d.need(result["state"] == "ready", "no confirmed result")
    if not d.local(root, "receipt.json").exists():
        d.write(root/"receipt.json", request=key, **fetch(root, result["url"], model, name=name))
    receipt = d.read(root, "receipt.json")
    d.need(receipt["request"] == key and receipt["file"] == name and receipt["state"] == "received"
           and receipt["sha256"] == d.sha(d.local(root, name)),
           "check original")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--wan", action="store_true", help="separately approved after confirmed LTX failure")
    modes = parser.add_mutually_exclusive_group()
    for flag, mode in (("--probe", "probe"), ("--execute-free-canary", "submit"), ("--resume", "resume")):
        modes.add_argument(flag, action="store_const", const=mode, dest="action")
    args = parser.parse_args()
    try:
        outcome = run(args.root, args.action or "dry", WAN if args.wan else LTX)
    except Exception as exc:
        outcome = dict(state="reconcile" if args.root.exists() else "blocked",
                       error=type(exc).__name__, http=getattr(exc, "code", None))
    print(json.dumps(outcome, ensure_ascii=False))
    raise SystemExit(2 if outcome.get("state") in ("failed", "blocked", "reconcile") else 0)
