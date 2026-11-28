"""Calibrate the character-mask colour threshold on this footage.

Problem found by audit: the film's characters are red, but the SET is lit by a
saturated orange-red wash, so a plain "red-ish" threshold puts ~50% of the
frame in the mask (the wall), which would let VACE repaint the background.

This script measures, per candidate threshold, how much of the frame each
connected component covers and how saturated it is, so we can pick a rule that
keeps the character's core red while leaving the muted wall alone.

Usage:
    python calibrate_red_threshold.py --frames DIR --indexes 0,125,555,1110
"""
import argparse
import os

import cv2
import numpy as np


def red_mask(frame_bgr, vmin, sat_min, ratio):
    b, g, r = [frame_bgr[:, :, i].astype(np.int16) for i in range(3)]
    mx = np.maximum(np.maximum(b, g), r)
    mn = np.minimum(np.minimum(b, g), b)
    sat = (mx - mn) / np.maximum(mx, 1)
    m = ((r > vmin) & (r > b * ratio) & (r > g * 1.12) & (sat > sat_min)).astype(np.uint8)
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    ap.add_argument("--indexes", default="0,125,555,1110,1665,740")
    args = ap.parse_args()

    files = sorted(os.listdir(args.frames))
    idxs = [int(x) for x in args.indexes.split(",")]

    print("%-6s %-22s %8s %8s %8s" % ("idx", "vmin/sat/ratio", "total%",
                                      "largest%", "n_comp>1%"))
    for vmin, sat_min, ratio in [(70, 0.45, 1.30), (90, 0.55, 1.45),
                                  (110, 0.60, 1.55), (120, 0.65, 1.60),
                                  (130, 0.70, 1.60), (140, 0.75, 1.60),
                                  (150, 0.78, 1.60)]:
        totals, largests, ncomps = [], [], []
        for idx in idxs:
            fp = os.path.join(args.frames, files[idx])
            frame = cv2.imread(fp)
            if frame is None:
                continue
            h, w = frame.shape[:2]
            rm = red_mask(frame, vmin, sat_min, ratio)
            n, lab, stats, _ = cv2.connectedComponentsWithStats(rm, 8)
            areas = []
            for j in range(1, n):
                a = int(stats[j][4])
                if a < 2000:
                    continue
                areas.append(a)
            areas.sort(reverse=True)
            totals.append(rm.mean())
            largests.append((areas[0] / float(w * h)) if areas else 0.0)
            ncomps.append(len([a for a in areas if a > 0.01 * w * h]))
        print("%-6d v%-4d s%-5.2f r%-5.2f %8.1f %8.1f %8.2f" % (
            -1, vmin, sat_min, ratio,
            np.mean(totals) * 100, np.mean(largests) * 100, np.mean(ncomps)))


if __name__ == "__main__":
    main()
