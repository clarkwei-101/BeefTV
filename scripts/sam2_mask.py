"""
Character mask generation for the clarkweiTV character-swap render (runs on DGX Spark).

The final render is a Wan2.1 VACE inpaint, so we need, for every frame of the
video, a binary mask saying "regenerate this region" (255) vs "keep the
original background" (0).

Why per-frame AMG instead of SAM2 video propagation
----------------------------------------------------
SAM2's video predictor drifts badly on this footage: tracking two characters
through a 179-frame shot grew the mask to 64% of the frame (it slid onto the
background wall). The drift is the classic occlusion failure -- the characters
move against a high-contrast red-lit set and the tracker latches onto the set.

So we run Automatic Mask Generator per frame and solve flicker with temporal
consistency instead of tracking:

  * every frame proposes candidate object masks,
  * the character filter (scripts/sam2_amg.py:character_score) rejects walls,
    floors and furniture using area / bbox-fill / border-touch / palette cues,
  * candidates are then matched against the previous frame's accepted bbox by
    IoU, so the same blob is followed across frames and masks do not swap
    identity or flicker between overlapping proposals.

The film palette is black + blood red + white, so a character blob has a
meaningful share of saturated-red or bright-neutral pixels.

Output:
    <out>/mask/<frame>.png    255 = regenerate (character), 0 = keep
    <out>/frames/<frame>.jpg  the extracted frames (reused by the renderer)
    <out>/summary.json        per-frame area report

Usage on DGX:
    python sam2_mask.py --video in.mp4 --out /tmp/masks --shots shots.json
"""
import argparse
import json
import os
import shutil

import cv2
import numpy as np

from sam2.build_sam import build_sam2
from sam2.automatic_mask_generator import SAM2AutomaticMaskGenerator

FPS = 30.0


def character_score(mask, frame_bgr):
    """Return (score in [0,1], reason). 0.0 means 'definitely not a character'."""
    # numpy treats a uint8 array as *integer* indices, not as a boolean mask, so
    # frame_bgr[mask] would silently sample only rows 0/1. Force bool.
    mask = np.asarray(mask).astype(bool)
    h, w = mask.shape
    area = float(mask.sum()) / (h * w)
    if area < 0.004 or area > 0.45:
        return 0.0, "area"

    ys, xs = np.nonzero(mask)
    if len(ys) < 200:
        return 0.0, "tiny"
    bbox_h = (ys.max() - ys.min() + 1) / float(h)
    bbox_w = (xs.max() - xs.min() + 1) / float(w)
    if bbox_h < 0.10:
        return 0.0, "flat"

    # A character is a compact blob, not a sprawling background region: the
    # filled fraction of its own bounding box must be high.
    fill = float(mask.sum()) / (bbox_h * h * bbox_w * w)
    if fill < 0.30:
        return 0.0, "sparse"

    touches = 0
    if ys.min() <= 1:
        touches += 1
    if ys.max() >= h - 2:
        touches += 1
    if xs.min() <= 1:
        touches += 1
    if xs.max() >= w - 2:
        touches += 1
    if touches >= 3:
        return 0.0, "scene"

    px = frame_bgr[mask]
    b = px[:, 0].astype(np.float32)
    g = px[:, 1].astype(np.float32)
    r = px[:, 2].astype(np.float32)
    mx = np.maximum(np.maximum(b, g), r)
    mn = np.minimum(np.minimum(b, g), r)
    sat = (mx - mn) / np.maximum(mx, 1.0)
    red = (r > 55) & (r > b + 18) & (r > g + 12)
    bright = mx > 105
    red_frac = float(red.mean())
    bright_frac = float(bright.mean())
    sat_mean = float(sat.mean())

    score = 0.0
    score += min(1.0, red_frac / 0.20) * 0.35
    score += min(1.0, bright_frac / 0.50) * 0.30
    score += min(1.0, sat_mean / 0.35) * 0.20
    aspect = bbox_h / max(bbox_w, 1e-6)
    if aspect > 1.0:
        score += 0.15
    return float(min(score, 1.0)), "ok"


def bbox_of(mask):
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def iou(a, b):
    if a is None or b is None:
        return 0.0
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1 + 1), max(0, iy2 - iy1 + 1)
    inter = iw * ih
    ua = (ax2 - ax1 + 1) * (ay2 - ay1 + 1) + (bx2 - bx1 + 1) * (by2 - by1 + 1) - inter
    return float(inter) / float(ua) if ua > 0 else 0.0


def extract_frames(video, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    cap = cv2.VideoCapture(video)
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        cv2.imwrite(os.path.join(out_dir, f"{idx:05d}.jpg"), frame,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        idx += 1
    cap.release()
    return idx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--shots", default=None, help="optional shots.json, for a per-shot report")
    ap.add_argument("--model", default="/home/clarkwei/sam2_ckpt/sam2.1_hiera_large.pt")
    ap.add_argument("--config", default="configs/sam2.1/sam2.1_hiera_l.yaml")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--points-per-side", type=int, default=16)
    ap.add_argument("--min-score", type=float, default=0.42)
    ap.add_argument("--max-objects", type=int, default=2)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--iou-bonus", type=float, default=0.35,
                    help="weight of the temporal IoU term in candidate ranking")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    frame_dir = os.path.join(args.out, "frames")
    mask_dir = os.path.join(args.out, "mask")
    os.makedirs(mask_dir, exist_ok=True)

    if os.path.isdir(frame_dir):
        shutil.rmtree(frame_dir)
    n = extract_frames(args.video, frame_dir)
    print(f"extracted {n} frames", flush=True)

    amg = SAM2AutomaticMaskGenerator(
        build_sam2(args.config, args.model, device=args.device, apply_postprocessing=False),
        points_per_side=args.points_per_side,
        points_per_batch=64,
        pred_iou_thresh=0.80,
        stability_score_thresh=0.90,
        box_nms_thresh=0.70,
        crop_n_layers=0,
        min_mask_region_area=25,
        output_mode="binary_mask",
    )
    print("AMG ready", flush=True)

    files = sorted(os.listdir(frame_dir))
    prev_boxes = []
    report = []
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))

    lo = args.start
    hi = args.end if args.end is not None else n
    for fi in range(lo, hi):
        name = files[fi]
        frame = cv2.imread(os.path.join(frame_dir, name))
        if frame is None:
            continue
        cands = []
        for m in amg.generate(frame):
            seg = m["segmentation"].astype(np.uint8)
            s, reason = character_score(seg, frame)
            if s <= 0:
                continue
            cands.append((s, seg, bbox_of(seg)))
        # temporal consistency: prefer the candidate that continues a previously
        # accepted blob, so the mask does not flicker onto a different object.
        ranked = []
        for s, seg, bb in cands:
            best_iou = max([iou(bb, pb) for pb in prev_boxes], default=0.0)
            ranked.append((s + args.iou_bonus * best_iou, s, best_iou, seg, bb))
        ranked.sort(key=lambda t: -t[0])

        keep = np.zeros(frame.shape[:2], np.uint8)
        accepted = []
        for rank, s, best_iou, seg, bb in ranked:
            if s < args.min_score:
                break
            if (keep.astype(bool) & seg.astype(bool)).sum() > 0.55 * max(1, int(seg.sum())):
                continue
            keep |= seg
            accepted.append(bb)
            if len(accepted) >= args.max_objects:
                break

        keep = cv2.dilate(keep, kernel, iterations=1)
        cv2.imwrite(os.path.join(mask_dir, os.path.splitext(name)[0] + ".png"), keep * 255)
        prev_boxes = accepted if accepted else prev_boxes

        area = float(keep.mean())  # keep is 0/1, so the mean IS the area fraction
        report.append({"frame": fi, "area": round(area, 5), "objects": len(accepted)})
        if fi % 25 == 0 or fi == hi - 1:
            print(f"  {name}: area={area*100:.2f}% objects={len(accepted)}", flush=True)

    with open(os.path.join(args.out, "report.json"), "w") as fh:
        json.dump(report, fh)

    areas = [r["area"] for r in report]
    print(f"\nframes={len(areas)} mean_area={np.mean(areas)*100:.2f}% "
          f"max={np.max(areas)*100:.2f}% empty={sum(1 for a in areas if a < 0.002)}", flush=True)
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
