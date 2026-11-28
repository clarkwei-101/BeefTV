#!/usr/bin/env python3
"""Check that a rendered Wan 2.2 i2v clip actually used the reference image.

A correct graph is not the same as a correct render: the Wan 2.2 I2V experts
decode a 36-channel latent, and a graph that silently fell back to the
text-to-video expert pair would still produce a plausible-looking clip with
no trace of the reference. The only honest check is to look at the first
frame of the produced video and confirm it carries the reference's colour.

The reference used here is a flat, saturated colour, so the first frame's
dominant hue is a reliable fingerprint of "the reference was honoured".
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.request

TOKEN = ""
for path in ("/tmp/proxy_token.txt",):
    if os.path.exists(path):
        TOKEN = open(path).read().strip()
        break

PROXY = os.environ.get("CLARKWEITV_PROXY_URL", "http://127.0.0.1:8198")


def fetch(url, timeout=300):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", default="/tmp/wan22-i2v-result.json")
    ap.add_argument("--reference-rgb", default="90,140,200")
    args = ap.parse_args()

    if not os.path.exists(args.result):
        print("no result file", file=sys.stderr)
        return 1
    state = json.load(open(args.result))
    print("status:", state.get("status"))
    print(json.dumps(state)[:1200])

    url = state.get("url") or state.get("video_url")
    if not url:
        # The proxy may return a relative /view URL.
        for value in state.values():
            if isinstance(value, str) and (value.startswith("http") or value.startswith("/view")):
                url = value
                break
    if not url:
        print("no video url in result", file=sys.stderr)
        return 1
    if url.startswith("/"):
        url = PROXY + url

    out = "/tmp/wan22-i2v.mp4"
    blob = fetch(url)
    with open(out, "wb") as fh:
        fh.write(blob)
    print(f"downloaded {len(blob)} bytes -> {out}")

    if subprocess.call(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", out]) != 0:
        print("ffprobe unavailable", file=sys.stderr)
        return 1

    first = "/tmp/wan22-i2v-frame0.png"
    if subprocess.call(["ffmpeg", "-y", "-v", "error", "-i", out, "-frames:v", "1", first]) != 0:
        print("ffmpeg frame extract failed", file=sys.stderr)
        return 1

    # Average the frame with ffmpeg itself so no image library is needed.
    probe = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", first, "-vf", "scale=1:1", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        capture_output=True,
    )
    if probe.returncode != 0 or len(probe.stdout) < 3:
        print("could not average the frame", file=sys.stderr)
        return 1
    r, g, b = probe.stdout[0], probe.stdout[1], probe.stdout[2]
    print(f"first frame average RGB = ({r}, {g}, {b})")
    print(f"reference RGB          = ({args.reference_rgb})")

    ref = [int(v) for v in args.reference_rgb.split(",")]
    dist = abs(r - ref[0]) + abs(g - ref[1]) + abs(b - ref[2])
    print(f"sum |delta| = {dist}")
    if dist <= 90:
        print("VERDICT: the first frame carries the reference colour")
        return 0
    print("VERDICT: the first frame does NOT carry the reference colour")
    return 1


if __name__ == "__main__":
    sys.exit(main())
