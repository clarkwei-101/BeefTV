"""Hue histogram of the masked region, output vs source.

The mean hue is a bad statistic over a mixed-colour region (it is a circular
quantity), so this prints the histogram of hue bins instead, separately for
the output and the source, restricted to the masked region.

Usage:
    python hue_hist.py --out video.mp4 --frames DIR --masks DIR
"""
import argparse
import os
import subprocess
import tempfile

import cv2
import numpy as np

BINS = [(0, 15, "red"), (15, 45, "orange"), (45, 70, "yellow"),
        (70, 170, "green"), (170, 200, "cyan"), (200, 260, "blue"),
        (260, 345, "magenta"), (345, 361, "red2")]


def hist(img, m, sat_min=0.35):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    hue = hsv[:, :, 0].astype(np.float32) * 2.0
    sat = hsv[:, :, 1].astype(np.float32) / 255.0
    sel = m & (sat > sat_min)
    if sel.sum() == 0:
        return None
    h = hue[sel]
    total = float(h.size)
    out = {}
    for lo, hi, name in BINS:
        out[name] = float(((h >= lo) & (h < hi)).sum() / total)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--frames", required=True)
    ap.add_argument("--masks", required=True)
    args = ap.parse_args()

    frames = sorted(f for f in os.listdir(args.frames) if f.endswith(".jpg"))
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", args.out,
                        "-fps_mode", "passthrough", os.path.join(td, "o_%05d.png")],
                       check=True)
        outs = sorted(os.listdir(td))
        for i in (0, len(outs) // 2, len(outs) - 1):
            o = cv2.imread(os.path.join(td, outs[i]))
            s = cv2.imread(os.path.join(args.frames, "%05d.jpg" % i))
            m = cv2.imread(os.path.join(args.masks, "%05d.png" % i), 0)
            if o is None or s is None or m is None:
                continue
            s = cv2.resize(s, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_AREA)
            m = cv2.resize(m, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_NEAREST)
            mb = m > 127
            ho = hist(o, mb)
            hs = hist(s, mb)
            print("frame %05d" % i)
            print("  %-9s %s" % ("", "  ".join("%s=%.2f" % (k, v)
                                             for k, v in ho.items())))
            print("  %-9s %s" % ("SOURCE", "  ".join("%s=%.2f" % (k, v)
                                                    for k, v in hs.items())))


if __name__ == "__main__":
    main()
