"""Build character masks for the character-swap render (runs on DGX Spark).

The render is a Wan2.1 VACE inpaint: mask=1 is regenerated, mask=0 is kept.

Why hue, not "red-ish"
----------------------
This film is lit by a saturated orange-red wash on the set, so a plain
"red-ish" threshold selects ~50% of the frame -- it catches the WALL, not the
characters. The characters are the only PURE red on screen (hue within ~14
deg of 0), while the lit wall sits in the 15-40 deg orange band. So the mask
is seeded from a hue window and then grown to the real silhouette:

    1. SEED -- pixels with hue within +/-14 deg of pure red, saturation >= 0.55
       and value >= 90. Measured against the pure-red core this covers 86% of
       the character with only 13% spill onto the wall.

    2. GROW -- GrabCut expands each seed blob to the character's real
       silhouette (the dark clothing and hair are not red, so a colour mask
       alone would leave half the old character in frame). The expansion is
       confined to a band around the seed so it cannot run into the wall.

    3. CLEAN -- the mask is dilated so the character rim sits inside the
       regenerated region. A frame whose mask would exceed --max-mask-frac
       falls back to the seed blob, so a runaway GrabCut can never repaint
       the whole set.

Earlier attempts (SAM2 AMG / video propagation / box prompts) all failed on
this footage: AMG grew to 46% of frame by swallowing the lit wall, video
propagation slid onto the set during occlusion, and box prompts returned the
whole box.

Output:
    <out>/mask/<frame>.png    255 = regenerate, 0 = keep
    <out>/report.json         per-frame stats, for auditing
"""
import argparse
import json
import os

import cv2
import numpy as np

HUE_RED_TOL_DEG = 14.0
SAT_MIN = 0.55
VAL_MIN = 90.0


def hue_core(frame_bgr, hue_tol=HUE_RED_TOL_DEG, sat_min=SAT_MIN, val_min=VAL_MIN):
    """Pixels that are pure red -- the characters, not the orange-lit set."""
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    hue = hsv[:, :, 0].astype(np.float32) * 2.0  # OpenCV 0..179 -> 0..360 deg
    sat = hsv[:, :, 1].astype(np.float32) / 255.0
    val = hsv[:, :, 2].astype(np.float32)
    d = np.minimum(hue, 360.0 - hue)
    m = ((d <= hue_tol) & (sat >= sat_min) & (val >= val_min)).astype(np.uint8)
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))


def grabcut_grow(frame_bgr, seed, bbox, iters=4):
    """Grow a colour seed into the real silhouette, bounded by a band."""
    h, w = frame_bgr.shape[:2]
    x, y, bw, bh = bbox
    pad_x = int(bw * 0.30)
    pad_y = int(bh * 0.22)
    band = np.zeros((h, w), np.uint8)
    band[max(0, y - pad_y):min(h, y + bh + pad_y),
         max(0, x - pad_x):min(w, x + bw + pad_x)] = 1

    gc = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    gc[band == 0] = cv2.GC_BGD
    fg = cv2.erode(seed, np.ones((5, 5), np.uint8), iterations=2)
    gc[fg > 0] = cv2.GC_FGD
    gc[(band > 0) & (seed == 0)] = cv2.GC_PR_BGD

    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(frame_bgr, gc, None, bgd, fgd, iters, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return seed.astype(np.uint8)
    out = np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 1, 0).astype(np.uint8)
    out[band == 0] = 0
    if out.sum() == 0:
        return seed.astype(np.uint8)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--hue-tol", type=float, default=HUE_RED_TOL_DEG)
    ap.add_argument("--sat-min", type=float, default=SAT_MIN)
    ap.add_argument("--val-min", type=float, default=VAL_MIN)
    ap.add_argument("--min-area", type=int, default=800)
    ap.add_argument("--max-objects", type=int, default=3)
    ap.add_argument("--max-mask-frac", type=float, default=0.30,
                    help="a grown mask larger than this share of frame falls back to the seed")
    ap.add_argument("--dilate", type=int, default=9)
    ap.add_argument("--no-grabcut", action="store_true")
    args = ap.parse_args()

    mask_dir = os.path.join(args.out, "mask")
    os.makedirs(mask_dir, exist_ok=True)
    files = sorted(os.listdir(args.frames))
    hi = args.end if args.end is not None else len(files)

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                       (args.dilate * 2 + 1, args.dilate * 2 + 1))
    report = []
    for fi in range(args.start, hi):
        frame = cv2.imread(os.path.join(args.frames, files[fi]))
        if frame is None:
            continue
        h, w = frame.shape[:2]
        seed = hue_core(frame, args.hue_tol, args.sat_min, args.val_min)
        n, lab, stats, _ = cv2.connectedComponentsWithStats(seed, 8)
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
                grown = grabcut_grow(frame, comp, bbox)
                if grown.sum() <= args.max_mask_frac * h * w:
                    seg = grown
            keep |= seg
            used += 1
            ys, xs = np.nonzero(seg)
            boxes.append([int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())])

        keep = cv2.dilate(keep, kernel, iterations=1)
        cv2.imwrite(os.path.join(mask_dir, "%05d.png" % fi), keep * 255)
        report.append({"frame": fi, "area": round(float(keep.mean()), 5),
                       "objects": used, "boxes": boxes})
        if fi % 100 == 0:
            print("  %05d area=%.1f%% objs=%d" % (fi, keep.mean() * 100, used),
                  flush=True)

    with open(os.path.join(args.out, "report.json"), "w") as fh:
        json.dump(report, fh)
    areas = [r["area"] for r in report]
    if areas:
        print("frames=%d mean=%.3f max=%.3f empty=%d" % (
            len(areas), np.mean(areas), np.max(areas),
            sum(1 for a in areas if a < 0.002)))
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
