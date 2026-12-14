"""Single free SKU, no fallback. Credentials never go to pricing or CDN hosts."""
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

if __package__:
    from . import director as d, media, router, zerogpu as z
else:
    import director as d
    import media
    import router
    import zerogpu as z

MODEL = "cogvideox-flash"
PRICING = "https://docs.bigmodel.cn/cn/guide/start/pricing.md"
PRICE_VERSION = "8eec145238af85adadb9c8e6ce9c86dde89c5f069e16015818c3cfb51c2477f0"
API = "https://open.bigmodel.cn/api/paas/v4/"
SUBMIT = API + "videos/generations"
QUERY = API + "async-result/"
CDNS = ("cdn.bigmodel.cn", "aigc-files.bigmodel.cn")
TASK = re.compile(r"[a-zA-Z0-9_-]{1,160}")


def configured():
    return bool(os.environ.get("ZHIPUAI_API_KEY", "").strip())


def open_url(req):
    return urllib.request.build_opener(z.NoRedirect()).open(req, timeout=45)


def check_price(text):
    rows = [line.strip().removeprefix(">").strip() for line in text.splitlines()
            if MODEL in line.lower()]
    d.need(len(rows) == 1 and [part.strip() for part in rows[0].split("|")] ==
           ["", "CogVideoX-Flash", "视频生成", "多分辨率", "免费", "不支持", ""],
           "free SKU not verified")


def probe():
    with open_url(PRICING) as response:
        raw = response.read(2_000_001)
    d.need(len(raw) <= 2_000_000, "unexpected price document")
    d.need(hashlib.sha256(raw).hexdigest() == PRICE_VERSION, "review changed pricing terms")
    check_price(raw.decode("utf8"))
    return dict(model=MODEL, stage="price_only", cash_limit=0, remaining=None,
                price="free", price_source=PRICING, price_version=PRICE_VERSION,
                admission="server_only")


def payload(prompt):
    d.need(0 < len(prompt) <= 512, "prompt exceeds Flash limit")
    return dict(model=MODEL, prompt=prompt, size="1920x1080", fps=30, quality="speed",
                with_audio=False, watermark_enabled=True)


def preview(project, node):
    data = payload(node["public_prompt"])
    key = router.digest([project["project_id"], node["shot_id"], node["scene_id"],
                         node["cast"], SUBMIT, QUERY, CDNS, PRICE_VERSION, data])
    return dict(state="dry_run", request=key, shot=node["shot_id"], public_prompt=data["prompt"],
                provider="bigmodel", model=MODEL, endpoint=SUBMIT, query=QUERY, cdns=CDNS,
                parameters=data, seconds=None, remaining=None, price_check="required",
                price_version=PRICE_VERSION, requires_verified_zero_spend=True,
                cash_limit=0, attachments=0)


def api(task=None, *, prompt=None):
    key = os.environ.get("ZHIPUAI_API_KEY", "").strip()
    d.need(key and key.isascii() and key.isprintable(), "missing local BigModel credential")
    if task is None:
        url, data = SUBMIT, json.dumps(payload(prompt)).encode()
    else:
        d.need(TASK.fullmatch(task) and prompt is None, "invalid task")
        url, data = QUERY + task, None
    req = urllib.request.Request(url, data=data, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with open_url(req) as response:
        result = json.loads(response.read(65536))
    d.need(result["model"].lower() == MODEL, "unexpected response model")
    return result


def submit(folder, key, prompt):
    try:
        result = api(prompt=prompt)
    except urllib.error.HTTPError as error:
        if error.code != 429:
            raise
        code = str(json.loads(error.read(65536))["error"]["code"])
        reason = {"1302": "rate limit", "1305": "busy", "1308": "quota",
                  "1310": "quota", "1113": "billing_block"}.get(code)
        if not reason:
            raise
        d.write(folder/"result.json", request=key, state="failed", reason=reason)
        return
    d.need(TASK.fullmatch(result["id"]), "invalid task")
    trace = result.get("request_id")
    d.write(folder/"event.json", request=key, event=result["id"],
            trace=router.digest(trace) if isinstance(trace, str) and trace else None)


def fetch(folder, url):
    link = urlsplit(url)
    d.need(link.scheme == "https" and link.netloc in CDNS and not link.fragment
           and re.fullmatch(r"/[A-Za-z0-9_./-]+\.mp4", link.path)
           and ".." not in link.path and url.isascii() and url.isprintable()
           and "\\" not in url, "unverified media host or format")
    path = d.local(folder, "shot.mp4")
    with open_url(url) as response:
        raw = response.read(64*1024*1024+1)
    d.need(len(raw) <= 64*1024*1024 and raw[4:8] == b"ftyp", "invalid MP4")
    expected = hashlib.sha256(raw).hexdigest()
    if path.exists():
        d.need(d.sha(path) == expected, "unverified local media")
    else:
        with path.open("xb") as out:
            out.write(raw)
    meta = media.probe(path)
    d.need((meta["width"],meta["height"]) == (1920,1080) and meta["sync"]
           and 0 < meta["duration"] <= 15 and not meta["audio"]
           and meta["fps"] == "30", "inspect Flash output")
    media.ff([*media.source(path), "-f", "null", "-"])
    d.need(d.sha(path) == expected, "media changed during verification")
    return dict(state="received", sha256=expected, media=meta, file=path.name,
                performance="unreviewed", publication=False)


def recover(folder, key):
    """Read only the original order. Never save a signed URL or server text."""
    if d.local(folder,"result.json").exists():
        failed = d.read(folder,"result.json")
        d.need(failed["request"] == key and failed["state"] == "failed", "invalid result")
        return failed
    if not d.local(folder,"event.json").exists():
        return dict(state="reconcile", request=key)
    event = d.read(folder,"event.json")
    d.need(event["request"] == key, "different event")
    if not d.local(folder,"receipt.json").exists():
        data = api(event["event"])
        # Some query responses return only request_id. Never unlock on an
        # unbound terminal response, even if the provider reports failure.
        if "id" in data:
            d.need(data["id"] == event["event"], "different task")
        if event.get("trace"):
            d.need(router.digest(data.get("request_id")) == event["trace"], "different request")
        else:
            d.need("id" in data, "unbound response")
        if data["task_status"] == "FAIL":
            d.write(folder/"result.json", request=key, state="failed", reason="service_error")
            return d.read(folder,"result.json")
        if data["task_status"] != "SUCCESS":
            return dict(state="reconcile", request=key)
        d.need(len(data["video_result"]) == 1, "unexpected output count")
        receipt = fetch(folder, data["video_result"][0]["url"])
        d.write(folder/"receipt.json", request=key, **receipt)
    result = d.read(folder,"receipt.json")
    d.need(result["request"] == key and result["state"] == "received"
           and result["file"] == "shot.mp4"
           and result["sha256"] == d.sha(d.local(folder,"shot.mp4")), "invalid receipt")
    return result
