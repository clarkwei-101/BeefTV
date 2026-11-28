"""Sweep character-mask thresholds and score them against a hue-based core.

The footage's SET is lit by an orange wash while the CHARACTERS are pure red,
so hue (not just "red-ish") is the discriminator: pure red sits near 0 deg,
the lit wall sits in the 15-40 deg band.

For each candidate rule we report:
  cov  -- fraction of the pure-red core covered by the mask (want high)
  leak -- fraction of the mask that is not core (want low)

Usage:
    python sweep_mask_params.py --frames DIR --indexes 0,125,555,...
"""
import argparse
import os

import cv2
import numpy as np

HUE_BINS = 12.0  # +- degrees around pure red


def hue_deg(frame_bgr):
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    return hsv[:, :, 0].astype(np.float32) * 2.0, hsv[:, :, 1].astype(np.float32) / 255.0, \
        hsv[:, :, 2].astype(np.float32)


def is_red(hue, sat, val, hue_tol, sat_min, v_min, b_ratio):
    # OpenCV hue is 0..179, scaled to degrees here (0..360); pure red ~0/360
    d = np.minimum(hue, 360.0 - hue)
    return (d <= hue_tol) & (sat >= sat_min) & (val >= v_min)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    ap.add_argument("--indexes", required=True)
    ap.add_argument("--core-hue-tol", type=float, default=12.0)
    ap.add_argument("--core-sat", type=float, default=0.55)
    ap.add_argument("--core-val", type=float, default=85.0)
    args = ap.parse_args()

    files = sorted(os.listdir(args.frames))
    idxs = [int(x) for x in args.indexes.split(",")]

    core_stats = []
    for i in idxs:
        f = cv2.imread(os.path.join(args.frames, files[i]))
        if f is None:
            continue
        hue, sat, val = hue_deg(f)
        b = f[:, :, 0].astype(np.float32)
        core = is_red(hue, sat, val, args.core_hue_tol, args.core_sat,
                      args.core_val, 1.55)
        core_stats.append((i, f, hue, sat, val, b, core))

    print("%-28s %6s %6s %7s %8s" % ("rule", "cov", "leak", "size", "score"))
    rules = []
    for hue_tol in (10, 14, 18):
        for sat_min in (0.45, 0.55, 0.65):
            for v_min in (70, 90, 110):
                for b_ratio in (1.4, 1.7):
                    rules.append((hue_tol, sat_min, v_min, b_ratio))

    results = []
    for hue_tol, sat_min, v_min, b_ratio in rules:
        covs, leaks, sizes = [], [], []
        for i, f, hue, sat, val, b, core in core_stats:
            m = is_red(hue, sat, val, hue_tol, sat_min, v_min, b_ratio) & (b * b_ratio < f[:, :, 2])
            if core.sum() == 0:
                continue
            inter = (m & core).sum()
            covs.append(inter / float(core.sum()))
            leaks.append(1.0 - inter / float(max(m.sum(), 1)))
            sizes.append(m.mean())
        if not covs:
            continue
        cov = float(np.mean(covs))
        leak = float(np.mean(leaks))
        size = float(np.mean(sizes))
        results.append((cov - leak, cov, leak, size, hue_tol, sat_min, v_min, b_ratio))

    results.sort(reverse=True)
    for score, cov, leak, size, ht, sm, vm, br in results[:14]:
        print("hue<=%-3.0f sat>=%.2f val>=%3d b*%.1f  %6.3f %6.3f %7.3f %8.3f" % (
            ht, sm, vm, br, cov, leak, size, score))


if __name__ == "__main__":
    main()
