#!/usr/bin/env python3
"""End-to-end check of the Wan video paths through the clarkweiTV proxy.

Each case submits a real job to ``POST /v1/video/generations`` on the local
proxy and polls ``GET /v1/video/generations/<id>`` until it reaches a terminal
state. The generated clip is then fetched back from the proxy's ``/view``
route so a "succeeded" status without a playable file is caught.

Cases:

  * ``wan-2.1-t2v-fast``  — Wan 2.1 T2V 1.3B, text only
  * ``wan-2.2-t2v``      — Wan 2.2 T2V A14B MoE pair, text only
  * ``wan-2.2-i2v``      — Wan 2.2 I2V A14B MoE pair, **with a reference
    image**, which is the case that exercises the 36-channel latent path
  * ``minimax-h3-fast``  — MiniMax H3 turbo 4-step, text to video + audio

The reference image is a small generated PNG so the test does not depend on
any asset in the repository.

Usage:
    python3 scripts/verify_video_models.py --cases wan-2.1-t2v-fast,wan-2.2-i2v
"""
import argparse
import io
import json
import os
import struct
import time
import urllib.error
import urllib.request
import zlib

PROXY = os.environ.get("CLARKWEITV_PROXY_URL", "http://127.0.0.1:8198")
TOKEN = ""
if os.path.exists("/tmp/proxy_token.txt"):
    with open("/tmp/proxy_token.txt") as fh:
        TOKEN = fh.read().strip()


def auth_headers():
    return {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}


def make_png(width=512, height=288):
    """Build a tiny solid-colour PNG without pulling in an image library."""
    raw = b""
    for y in range(height):
        raw += b"\x00"
        for x in range(width):
            raw += bytes(((x * 255) // width, (y * 255) // height, 128))

    def chunk(tag, payload):
        body = tag + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def http_json(method, path, payload=None, timeout=60, extra=None):
    url = PROXY + path
    data = None
    headers = dict(auth_headers())
    if extra:
        headers.update(extra)
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    if not body:
        return {}
    return json.loads(body)


def submit(model, prompt, image_urls=None, size="16:9", seconds=2):
    payload = {
        "model": model,
        "prompt": prompt,
        "size": size,
        "seconds": seconds,
    }
    if image_urls:
        payload["image_urls"] = image_urls
    resp = http_json("POST", "/v1/video/generations", payload, timeout=120)
    task_id = resp.get("id")
    if not task_id:
        raise RuntimeError(f"no task id in submit response: {resp}")
    return task_id


def poll(task_id, deadline_s=2400):
    deadline = time.time() + deadline_s
    last = None
    while time.time() < deadline:
        try:
            resp = http_json("GET", f"/v1/video/generations/{task_id}", timeout=30)
        except Exception as exc:  # noqa: BLE001
            last = f"poll error: {exc}"
            time.sleep(10)
            continue
        status = resp.get("status")
        if status != last:
            print(f"    status: {status}", flush=True)
            last = status
        if status in ("succeeded", "failed", "cancelled"):
            return resp
        time.sleep(10)
    return {"status": "timeout"}


def fetch_result_bytes(resp):
    """Pull the produced clip through the proxy's media route."""
    candidates = []
    for key in ("url", "video_url", "data"):
        value = resp.get(key)
        if isinstance(value, str) and value:
            candidates.append(value)
    for item in resp.get("data") or []:
        if isinstance(item, dict):
            for key in ("url", "video_url"):
                if isinstance(item.get(key), str):
                    candidates.append(item[key])
        elif isinstance(item, str):
            candidates.append(item)
    for key in ("videos", "video"):
        value = resp.get(key)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict) and isinstance(item.get("url"), str):
                    candidates.append(item["url"])
        elif isinstance(value, str):
            candidates.append(value)

    for url in candidates:
        if url.startswith("/"):
            url = PROXY + url
        if url.startswith("http://127.0.0.1") or url.startswith("http://localhost"):
            # The proxy returns a loopback URL; rewrite it to the DGX-visible
            # host the proxy itself uses so the fetch actually works.
            url = url.replace("http://127.0.0.1:8198", PROXY).replace(
                "http://localhost:8198", PROXY
            )
        try:
            req = urllib.request.Request(url, headers=auth_headers())
            with urllib.request.urlopen(req, timeout=180) as resp_bytes:
                blob = resp_bytes.read()
            if len(blob) > 1000:
                return url, len(blob), blob[:12].hex()
        except Exception as exc:  # noqa: BLE001
            print(f"    fetch {url[:70]} failed: {exc}", flush=True)
    return None, 0, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--cases",
        default="wan-2.1-t2v-fast,wan-2.2-t2v,wan-2.2-i2v,minimax-h3-fast",
    )
    ap.add_argument("--seconds", type=int, default=2)
    ap.add_argument("--out", default="/tmp/video-model-verification.json")
    args = ap.parse_args()

    results = []
    for case in [c.strip() for c in args.cases.split(",") if c.strip()]:
        print(f"[case] {case}", flush=True)
        image_urls = None
        if case.endswith("-i2v"):
            # A real reference image has to reach the model, otherwise the
            # proxy silently falls back to the T2V expert pair and the case
            # would "pass" without ever exercising the I2V path.
            image_urls = ["data:image/png;base64," + _b64(make_png())]
        started = time.time()
        try:
            task_id = submit(
                case,
                "a paper boat drifting on a calm river, cinematic",
                image_urls=image_urls,
                seconds=args.seconds,
            )
            print(f"    task {task_id}", flush=True)
            resp = poll(task_id)
            status = resp.get("status")
            url, size, magic = fetch_result_bytes(resp)
            elapsed = round(time.time() - started, 1)
            print(
                f"    -> status={status} elapsed={elapsed}s bytes={size} magic={magic}",
                flush=True,
            )
            results.append(
                {
                    "case": case,
                    "task_id": task_id,
                    "status": status,
                    "elapsed_s": elapsed,
                    "bytes": size,
                    "magic": magic,
                    "ok": status == "succeeded" and size > 1000,
                }
            )
        except Exception as exc:  # noqa: BLE001
            print(f"    -> ERROR {exc}", flush=True)
            results.append(
                {"case": case, "status": "error", "error": str(exc), "ok": False}
            )

    with open(args.out, "w") as fh:
        json.dump(results, fh, indent=2)
    ok = sum(1 for r in results if r.get("ok"))
    print(f"SUMMARY {ok}/{len(results)} passed", flush=True)
    for item in results:
        print(
            f"  {item['case']:22} {item.get('status')} {item.get('elapsed_s')}s "
            f"bytes={item.get('bytes')} ok={item.get('ok')}",
            flush=True,
        )


def _b64(data):
    import base64

    return base64.b64encode(data).decode()


if __name__ == "__main__":
    main()
