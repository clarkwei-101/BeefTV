"""
Fill the shard-boundary frames that the parallel mask shards skipped.

The parallel run split 1848 frames into 6 shards and each shard skipped its
own boundary frame, so 9 frames ended up with no mask at all. VACE zips
frames and masks by position, so a missing mask silently shortens a shot.
This recomputes exactly those frames with the same colour + GrabCut pipeline
(`character_masks.py`) so the masks are bit-for-bit consistent with the rest.

Usage:
    python fill_masks.py --frames /tmp/cmfinal/frames --out /tmp/mask_fill \
        --indexes 304,305,...
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from character_masks import grabcut_refine, red_components  # noqa: E402


def mask_for(frame, max_objects=2, min_area=2500, max_mask_frac=0.60, dilate=9):
    h, w = frame.shape[:2]
    keep = np.zeros((h, w), np.uint8)
    used = 0
    boxes = []
    for area, ci, bbox, lab in red_components(frame, min_area):
        if used >= max_objects:
            break
        comp = (lab == ci).astype(np.uint8)
        x, y, bw, bh = bbox
        touches = sum([y <= 1, y + bh >= h - 2, x <= 1, x + bw >= w - 2])
        if touches >= 3:
            continue
        seg = comp
        refined = grabcut_refine(frame, comp, bbox)
        if refined.sum() <= max_mask_frac * h * w:
            seg = refined
        keep |= seg
        used += 1
        ys, xs = np.nonzero(seg)
        boxes.append([int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())])
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                       (dilate * 2 + 1, dilate * 2 + 1))
    keep = cv2.dilate(keep, kernel, iterations=1)
    return keep, used, boxes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--indexes", required=True)
    args = ap.parse_args()

    mask_dir = os.path.join(args.out, "mask")
    os.makedirs(mask_dir, exist_ok=True)
    indexes = [int(x) for x in args.indexes.split(",") if x.strip()]
    report = []
    for i in indexes:
        src = os.path.join(args.frames, "%05d.jpg" % i)
        frame = cv2.imread(src)
        if frame is None:
            print("skip %d: frame missing" % i, flush=True)
            continue
        keep, used, boxes = mask_for(frame)
        name = "%05d.png" % i
        cv2.imwrite(os.path.join(mask_dir, name), keep * 255)
        report.append({"frame": i, "area": round(float(keep.mean()), 5),
                       "objects": used, "boxes": boxes})
        print("%s area=%.2f%% objs=%d" % (name, keep.mean() * 100, used), flush=True)

    with open(os.path.join(args.out, "report.json"), "w") as fh:
        json.dump(report, fh)
    print("filled", len(report), flush=True)


if __name__ == "__main__":
    main()
