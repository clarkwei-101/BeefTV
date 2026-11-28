"""Generate masks for a frame range with explicit threshold parameters.

Used to iterate on the character mask without re-running the whole video.
Wraps `character_masks.saturated_red` / `grabcut_refine` so the parameters
can be tuned from the command line.

Usage:
    python make_masks.py --frames /tmp/vacemasks/frames --out /tmp/mtest \
        --start 0 --end 60 --vmin 90 --sat 0.55 --ratio 1.45
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from character_masks import grabcut_refine  # noqa: E402


def red_mask(frame_bgr, vmin, sat_min, ratio, g_ratio=1.12):
    b, g, r = [frame_bgr[:, :, i].astype(np.int16) for i in range(3)]
    mx = np.maximum(np.maximum(b, g), r)
    mn = np.minimum(np.minimum(b, g), b)
    sat = (mx - mn) / np.maximum(mx, 1)
    m = ((r > vmin) & (r > b * ratio) & (r > g * g_ratio) &
         (sat > sat_min)).astype(np.uint8)
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--vmin", type=int, default=90)
    ap.add_argument("--sat", type=float, default=0.55)
    ap.add_argument("--ratio", type=float, default=1.45)
    ap.add_argument("--g-ratio", type=float, default=1.12)
    ap.add_argument("--min-area", type=int, default=1200)
    ap.add_argument("--max-objects", type=int, default=3)
    ap.add_argument("--max-mask-frac", type=float, default=0.45)
    ap.add_argument("--dilate", type=int, default=9)
    ap.add_argument("--no-grabcut", action="store_true")
    args = ap.parse_args()

    mask_dir = os.path.join(args.out, "mask")
    os.makedirs(mask_dir, exist_ok=True)
    files = sorted(os.listdir(args.frames))
    hi = args.end if args.end is not None else len(files)

    report = []
    for fi in range(args.start, hi):
        frame = cv2.imread(os.path.join(args.frames, files[fi]))
        if frame is None:
            continue
        h, w = frame.shape[:2]
        rm = red_mask(frame, args.vmin, args.sat, args.ratio, args.g_ratio)
        n, lab, stats, _ = cv2.connectedComponentsWithStats(rm, 8)
        comps = []
        for j in range(1, n):
            area = int(stats[j][4])
            if area < args.min_area:
                continue
            x, y, cw, ch = stats[j][:4]
            comps.append((area, j, (int(x), int(y), int(x + cw), int(y + ch))))
        comps.sort(key=lambda t: -t[0])

        keep = np.zeros((h, w), np.uint8)
        used = 0
        boxes = []
        for area, j, bbox in comps:
            if used >= args.max_objects:
                break
            comp = (lab == j).astype(np.uint8)
            x, y, cw, ch = bbox
            touches = sum([y <= 1, y + ch >= h - 2, x <= 1, x + cw >= w - 2])
            if touches >= 3:
                continue
            seg = comp
            if not args.no_grabcut:
                refined = grabcut_refine(frame, comp, bbox)
                if refined.sum() <= args.max_mask_frac * h * w:
                    seg = refined
            keep |= seg
            used += 1
            ys, xs = np.nonzero(seg)
            boxes.append([int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())])

        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                           (args.dilate * 2 + 1, args.dilate * 2 + 1))
        keep = cv2.dilate(keep, kernel, iterations=1)
        cv2.imwrite(os.path.join(mask_dir, "%05d.png" % fi), keep * 255)
        report.append({"frame": fi, "area": round(float(keep.mean()), 5),
                       "objects": used, "boxes": boxes})

    with open(os.path.join(args.out, "report.json"), "w") as fh:
        json.dump(report, fh)
    areas = [r["area"] for r in report]
    if areas:
        print("frames=%d mean=%.3f max=%.3f empty=%d" % (
            len(areas), np.mean(areas), np.max(areas),
            sum(1 for a in areas if a < 0.002)))
    print("DONE")


if __name__ == "__main__":
    main()
