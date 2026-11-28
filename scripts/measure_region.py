"""Measure what the VACE render actually painted in the masked region.

The question this answers: does the output's masked region contain the NEW
character (from the prompt + reference) or the OLD one (copied from the
input)? Colour statistics alone cannot tell "red-haired woman" from "red
bird", but they can tell "a red anime character" from "an orange lit wall",
which is the failure we are guarding against (the mask swallowing the set).

Reported per frame:
  * mean hue/sat/val inside the mask, output vs source
  * the fraction of the masked region whose hue is within 14 deg of pure red
    (the character's hue) -- output vs source
  * the pixel-wise change inside the mask

Usage:
    python measure_region.py --out video.mp4 --frames DIR --masks DIR [--step 4]
"""
import argparse
import os
import subprocess
import tempfile

import cv2
import numpy as np


def stats(img, m):
    """hue/sat/val stats inside mask m (bool)."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    hue = hsv[:, :, 0].astype(np.float32) * 2.0
    sat = hsv[:, :, 1].astype(np.float32) / 255.0
    val = hsv[:, :, 2].astype(np.float32)
    if m.sum() == 0:
        return None
    d = np.minimum(hue, 360.0 - hue)
    return {
        "hue": float(hue[m].mean()),
        "sat": float(sat[m].mean()),
        "val": float(val[m].mean()),
        "pure_red_frac": float(((d <= 14) & (sat > 0.55)).sum() / float(m.sum())),
        "orange_frac": float((((hue >= 15) & (hue <= 45)) & (sat > 0.35)).sum()
                              / float(m.sum())),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--frames", required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--step", type=int, default=4)
    args = ap.parse_args()

    frames = sorted(f for f in os.listdir(args.frames) if f.endswith(".jpg"))
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", args.out,
                        "-fps_mode", "passthrough", os.path.join(td, "o_%05d.png")],
                       check=True)
        outs = sorted(os.listdir(td))
        rows = []
        for i in range(0, len(outs), args.step):
            o = cv2.imread(os.path.join(td, outs[i]))
            if o is None:
                continue
            name = "%05d" % i
            s = cv2.imread(os.path.join(args.frames, name + ".jpg"))
            m = cv2.imread(os.path.join(args.masks, name + ".png"), 0)
            if s is None or m is None:
                continue
            s = cv2.resize(s, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_AREA)
            m = cv2.resize(m, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_NEAREST)
            mb = m > 127
            so = stats(o, mb)
            ss = stats(s, mb)
            if not so or not ss:
                continue
            d = np.abs(s.astype(np.float32) - o.astype(np.float32)).mean(axis=2)
            rows.append((name, so, ss, float(d[mb].mean()) if mb.sum() else 0.0))

    if not rows:
        print("no rows")
        return
    print("%-8s %-30s %-30s %8s" % ("frame", "OUTPUT (hue/sat/val/red/orange)",
                                    "SOURCE (hue/sat/val/red/orange)", "in-diff"))
    for name, so, ss, dd in rows:
        print("%-8s %5.0f %4.2f %5.0f %5.2f %5.2f    %5.0f %4.2f %5.0f %5.2f %5.2f %8.1f" % (
            name, so["hue"], so["sat"], so["val"], so["pure_red_frac"],
            so["orange_frac"], ss["hue"], ss["sat"], ss["val"],
            ss["pure_red_frac"], ss["orange_frac"], dd))
    print("--- means ---")
    print("output: hue=%.0f sat=%.2f val=%.0f pure_red=%.2f orange=%.2f" % (
        np.mean([r[1]["hue"] for r in rows]), np.mean([r[1]["sat"] for r in rows]),
        np.mean([r[1]["val"] for r in rows]),
        np.mean([r[1]["pure_red_frac"] for r in rows]),
        np.mean([r[1]["orange_frac"] for r in rows])))
    print("source: hue=%.0f sat=%.2f val=%.0f pure_red=%.2f orange=%.2f" % (
        np.mean([r[2]["hue"] for r in rows]), np.mean([r[2]["sat"] for r in rows]),
        np.mean([r[2]["val"] for r in rows]),
        np.mean([r[2]["pure_red_frac"] for r in rows]),
        np.mean([r[2]["orange_frac"] for r in rows])))
    print("mean in-mask abs diff: %.1f" % np.mean([r[3] for r in rows]))


if __name__ == "__main__":
    main()
