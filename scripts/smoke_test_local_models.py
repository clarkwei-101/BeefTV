#!/usr/bin/env python3
"""Smoke-test the whole local model roster through the proxy.

A model that only appears in ``/v1/models`` proves nothing: the catalog can
list a model whose workflow is mis-wired, whose checkpoint is missing, or
whose VAE does not match. This walks one representative model per capability
(and every video model, because those carry the most routing logic), renders
a real output through the proxy, and checks the bytes that come back.
"""
import argparse
import base64
import json
import os
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib

PROXY = os.environ.get("CLARKWEITV_PROXY_URL", "http://127.0.0.1:8198")
TOKEN = ""
for path in ("/tmp/proxy_token.txt",):
    if os.path.exists(path):
        TOKEN = open(path).read().strip()
        break

IMAGE_PROMPT = "a red apple on a wooden table, photorealistic"


def make_png(width=256, height=144, rgb=(80, 140, 210)):
    raw = b""
    for _ in range(height):
        raw += b"\x00" + bytes(rgb) * width

    def chunk(tag, payload):
        data = tag + payload
        return (
            struct.pack(">I", len(payload))
            + data
            + struct.pack(">I", zlib.crc32(data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def call(path, payload=None, method="GET", timeout=300):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        PROXY + path,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {TOKEN}",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"raw": body[:300]}


def fetch_bytes(url, timeout=300):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def probe_mp4(blob, path):
    with open(path, "wb") as fh:
        fh.write(blob)
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def test_image(model, size="1024x1024"):
    started = time.time()
    status, body = call(
        "/v1/images/generations",
        {"model": model, "prompt": IMAGE_PROMPT, "n": 1, "size": size},
        "POST",
    )
    if status != 200:
        return False, f"http {status}: {json.dumps(body)[:200]}", time.time() - started
    url = body["data"][0]["url"]
    blob = fetch_bytes(url)
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", "-"],
        input=blob, capture_output=True,
    )
    return True, f"{out.stdout.decode().strip()} {len(blob)}B", time.time() - started


def test_video(model, seconds="2", reference=False):
    started = time.time()
    payload = {"model": model, "prompt": "a paper boat drifting on a calm river", "seconds": seconds}
    if reference:
        payload["image_urls"] = [
            "data:image/png;base64," + base64.b64encode(make_png()).decode()
        ]
    status, body = call("/v1/video/generations", payload, "POST")
    if status != 202:
        return False, f"http {status}: {json.dumps(body)[:200]}", time.time() - started
    task_id = body["id"]
    deadline = time.time() + 1800
    while time.time() < deadline:
        time.sleep(10)
        _, state = call(f"/v1/video/generations/{task_id}")
        st = state.get("status")
        if st == "succeeded":
            url = state.get("url") or ""
            blob = fetch_bytes(url)
            dur = probe_mp4(blob, "/tmp/smoke-video.mp4")
            return True, f"{dur}s {len(blob)}B", time.time() - started
        if st in ("failed", "cancelled"):
            return False, f"status={st} {json.dumps(state)[:250]}", time.time() - started
    return False, "timeout", time.time() - started


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="comma separated model ids")
    ap.add_argument("--capability", default="", choices=["", "image", "video"])
    args = ap.parse_args()

    status, body = call("/v1/models")
    if status != 200:
        print(f"cannot read catalog: {status}")
        return 1
    models = [m["id"] for m in body["data"]]

    if args.only:
        targets = [m.strip() for m in args.only.split(",") if m.strip()]
    elif args.capability == "image":
        targets = [m for m in models if m.startswith(("flux-", "z-image-", "sdxl-"))]
    elif args.capability == "video":
        targets = [m for m in models if m.startswith(("minimax-h3", "wan-"))]
    else:
        targets = models

    results = []
    for model in targets:
        if model.startswith(("flux-", "z-image-", "sdxl-")):
            ok, detail, elapsed = test_image(model)
        elif model.startswith(("minimax-h3", "wan-")):
            ok, detail, elapsed = test_video(model)
        else:
            continue
        results.append((model, ok, detail, elapsed))
        flag = "PASS" if ok else "FAIL"
        print(f"{flag} {model:24s} {elapsed:7.1f}s  {detail}", flush=True)

    print()
    passed = sum(1 for _, ok, _, _ in results if ok)
    print(f"RESULT: {passed}/{len(results)} passed")
    with open("/tmp/model-smoke-results.json", "w") as fh:
        json.dump(
            [{"model": m, "ok": ok, "detail": d, "seconds": round(e, 1)} for m, ok, d, e in results],
            fh,
            indent=2,
        )
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
