#!/usr/bin/env python3
"""End-to-end check of the Wan 2.2 image-to-video path through the proxy.

The task requires proving that ``wan-2.2-i2v`` actually works with a
reference image, not merely that the model id appears in the catalog. The
proxy stages the reference into the DGX ComfyUI input folder, wires it into
``WanVideoImageToVideoEmbeds``, and the Wan 2.2 A14B experts are a
high-noise/low-noise pair whose channel counts only match when the image
latent is really present.

The reference is a locally generated PNG, passed as a ``data:`` URI, so the
check does not depend on any public URL being reachable.
"""
import argparse
import base64
import json
import os
import struct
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


def make_png(width=512, height=288, rgb=(90, 140, 200)):
    """Build a tiny valid RGB PNG without pulling in an image library."""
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


def post_json(path, payload, timeout=120):
    req = urllib.request.Request(
        PROXY + path,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {TOKEN}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"raw": body[:600]}


def get_json(path, timeout=60):
    req = urllib.request.Request(
        PROXY + path, headers={"Authorization": f"Bearer {TOKEN}"}, method="GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"raw": body[:600]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="wan-2.2-i2v")
    ap.add_argument("--prompt", default="a paper boat drifting on a calm river, cinematic")
    ap.add_argument("--seconds", type=int, default=2)
    ap.add_argument("--poll", type=int, default=1500)
    ap.add_argument("--out", default="/tmp/wan22-i2v-result.json")
    args = ap.parse_args()

    png = make_png()
    data_uri = "data:image/png;base64," + base64.b64encode(png).decode()

    print(f"submitting {args.model} with a {len(png)}-byte reference", flush=True)
    status, body = post_json(
        "/v1/video/generations",
        {
            "model": args.model,
            "prompt": args.prompt,
            "seconds": str(args.seconds),
            "image_urls": [data_uri],
        },
    )
    print(f"submit -> http {status}: {json.dumps(body)[:400]}", flush=True)
    if status != 202:
        print("SUBMIT FAILED", flush=True)
        return 1

    task_id = body.get("id")
    if not task_id:
        print("no task id in response", flush=True)
        return 1

    deadline = time.time() + args.poll
    while time.time() < deadline:
        time.sleep(10)
        code, state = get_json(f"/v1/video/generations/{task_id}")
        st = state.get("status")
        print(f"  poll -> http {code} status={st}", flush=True)
        if st in ("succeeded", "failed", "cancelled"):
            with open(args.out, "w") as fh:
                json.dump(state, fh, indent=2)
            print("FINAL " + json.dumps(state)[:900], flush=True)
            return 0 if st == "succeeded" else 1

    print("TIMED OUT", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
