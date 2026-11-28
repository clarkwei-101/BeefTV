"""
SAM2 automatic mask generation for clarkweiTV character swaps (runs on DGX Spark).

For every frame of every shot we let SAM2 propose object masks, then keep only
the masks that look like a *character* and write them out as a binary mask:

    <out>/mask_<shot>/<frame>.png    255 = character (regenerate this region)
                                    0   = background (keep as-is)

Why not point prompts: the source characters are stylised anime/CG renders and
appear/disappear between shots, so hand-placed click points are brittle. AMG
plus a character-likeness filter works uniformly across all 26 shots.

Character filter cues (all cheap, all measured on the mask itself):
  * area within [0.2%, 65%] of the frame
  * height >= 6% of the frame (a character occupies real vertical space)
  * does not touch 3+ frame borders (that is a wall/floor/prop, not a subject)
  * colour: the film's palette is black + blood red + white, so a character mask
    has a meaningful share of saturated-red or bright-neutral pixels

Usage on DGX:
    python sam2_amg.py --video in.mp4 --shots shots.json --out /tmp/sam2out
"""
import argparse
import json
import os
import shutil

import cv2
import numpy as np

from sam2.build_sam import build_sam2_video_predictor
from sam2.automatic_mask_generator import SAM2AutomaticMaskGenerator


def extract_shot_frames(video, shot, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    cap = cv2.VideoCapture(video)
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(shot["start"] * 30)))
    idx = int(round(shot["start"] * 30))
    end = int(round(shot["end"] * 30))
    while idx <= end:
        ok, frame = cap.read()
        if not ok:
            break
        cv2.imwrite(
            os.path.join(out_dir, f"{idx:05d}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 95]
        )
        idx += 1
    cap.release()
    return idx - int(round(shot["start"] * 30))


def character_score(mask, frame_bgr):
    """Return (score in [0,1], reason). 0.0 means 'definitely not a character'."""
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
    # silhouette cue: a standing figure is taller than wide
    aspect = bbox_h / max(bbox_w, 1e-6)
    if aspect > 1.0:
        score += 0.15
    return float(min(score, 1.0)), "ok"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--shots", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="/home/clarkwei/sam2_ckpt/sam2.1_hiera_large.pt")
    ap.add_argument("--config", default="configs/sam2.1/sam2.1_hiera_l.yaml")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--points-per-side", type=int, default=16)
    ap.add_argument("--min-score", type=float, default=0.42)
    ap.add_argument("--max-per-frame", type=int, default=2)
    ap.add_argument("--only-shot", type=int, default=None)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    with open(args.shots) as fh:
        shots = json.load(fh)
    if args.only_shot is not None:
        shots = [s for s in shots if s["id"] == args.only_shot]

    print("loading AMG...", flush=True)
    # NOTE: SAM2AutomaticMaskGenerator.from_pretrained() only accepts the HuggingFace
    # repo ids in HF_MODEL_ID_TO_FILENAMES, so a local .pt path raises KeyError.
    # Build the pieces by hand instead.
    from sam2.modeling.sam2_base import SAM2Base
    from sam2.build_sam import build_sam2

    sam_model = build_sam2(
        args.config,
        args.model,
        device=args.device,
        apply_postprocessing=False,
    )
    amg = SAM2AutomaticMaskGenerator(
        sam_model,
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

    for shot in shots:
        sid = shot["id"]
        frame_dir = os.path.join(args.out, f"shot_{sid:03d}")
        mask_dir = os.path.join(args.out, f"mask_{sid:03d}")
        dbg_dir = os.path.join(args.out, f"dbg_{sid:03d}")
        os.makedirs(mask_dir, exist_ok=True)
        if os.path.isdir(frame_dir):
            shutil.rmtree(frame_dir)
        n = extract_shot_frames(args.video, shot, frame_dir)
        print(f"\n=== shot {sid}: {n} frames", flush=True)

        files = sorted(
            os.path.join(frame_dir, f) for f in os.listdir(frame_dir) if f.endswith(".jpg")
        )
        for f in files:
            frame = cv2.imread(f)
            masks = amg.generate(frame)
            scored = []
            for m in masks:
                s, reason = character_score(m["segmentation"], frame)
                if s > 0:
                    scored.append((s, m["segmentation"], reason))
            scored.sort(key=lambda t: -t[0])

            keep = np.zeros(frame.shape[:2], np.uint8)
            chosen = []
            for s, seg, reason in scored:
                if s < args.min_score:
                    break
                # avoid stacking nested / overlapping masks
                if (keep.astype(bool) & seg.astype(bool)).sum() > 0.55 * max(1, seg.sum()):
                    continue
                keep |= seg.astype(np.uint8)
                chosen.append((round(s, 3), reason, int(seg.sum())))
                if len(chosen) >= args.max_per_frame:
                    break

            out = os.path.join(mask_dir, os.path.basename(f).replace(".jpg", ".png"))
            cv2.imwrite(out, keep * 255)
            if args.debug:
                vis = frame.copy()
                vis[keep.astype(bool)] = (0, 0, 255)
                cv2.imwrite(os.path.join(dbg_dir, os.path.basename(f)), vis) if os.path.isdir(
                    dbg_dir
                ) else None
            print(
                f"  {os.path.basename(f)}: {100*keep.mean():.2f}% {chosen}",
                flush=True,
            )

    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
