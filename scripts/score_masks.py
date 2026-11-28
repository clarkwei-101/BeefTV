"""Score character masks without human eyes.

We cannot see the frames in this session, so the mask quality is measured
against a proxy ground truth: the "character core" -- the most strongly
saturated red pixels in the frame (high V, high saturation, red dominant).

Two errors matter, in opposite directions:
  * MISS  -- character core pixels that the mask does not cover. The old
    characters would survive in the output.
  * LEAK  -- mask pixels that are not character core. If the mask swallows the
    orange-lit wall or the black background, VACE repaints the set and the
    result loses the original environment.

A good mask has high coverage and low leak.

Usage:
    python score_masks.py --frames DIR --masks DIR [--step 25]
"""
import argparse
import os

import cv2
import numpy as np


def core_mask(frame_bgr, vmin=125, sat_min=0.68, ratio=1.55):
    b, g, r = [frame_bgr[:, :, i].astype(np.int16) for i in range(3)]
    mx = np.maximum(np.maximum(b, g), r)
    mn = np.minimum(np.minimum(b, g), b)
    sat = (mx - mn) / np.maximum(mx, 1)
    return ((r > vmin) & (r > b * ratio) & (r > g * 1.12) &
            (sat > sat_min)).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--step", type=int, default=25)
    args = ap.parse_args()

    files = [f for f in sorted(os.listdir(args.frames))
             if os.path.exists(os.path.join(args.masks, os.path.splitext(f)[0] + ".png"))]
    covs, leaks, sizes = [], [], []
    for i in range(0, len(files), args.step):
        f = cv2.imread(os.path.join(args.frames, files[i]))
        m = cv2.imread(os.path.join(args.masks, files[i]))
        if f is None or m is None:
            continue
        if m.shape != f.shape[:2]:
            m = cv2.resize(m, (f.shape[1], f.shape[0]), interpolation=cv2.INTER_NEAREST)
        mb = (m > 127)
        core = core_mask(f).astype(bool)
        cs = core.sum()
        if cs == 0:
            continue
        inter = (mb & core).sum()
        covs.append(inter / float(cs))
        leaks.append(1.0 - inter / float(max(mb.sum(), 1)))
        sizes.append(mb.mean())
    if not covs:
        print("no frames scored")
        return
    covs = np.array(covs)
    leaks = np.array(leaks)
    sizes = np.array(sizes)
    print("frames scored: %d" % len(covs))
    print("coverage (core covered by mask): mean=%.3f p10=%.3f p50=%.3f" % (
        covs.mean(), np.percentile(covs, 10), np.percentile(covs, 50)))
    print("leak     (mask not core)       : mean=%.3f p50=%.3f p90=%.3f" % (
        leaks.mean(), np.percentile(leaks, 50), np.percentile(leaks, 90)))
    print("mask size                       : mean=%.3f max=%.3f" % (
        sizes.mean(), sizes.max()))
    print("SCORE coverage - leak = %.3f" % (covs.mean() - leaks.mean()))


if __name__ == "__main__":
    main()
