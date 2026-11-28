"""
SAM2 character tracking for clarkweiTV character swaps (runs on DGX Spark).

Per shot we need a temporally stable mask covering the characters, because the
final render is a Wan2.1 VACE inpaint: mask=1 -> regenerated, mask=0 -> kept.

Per-frame AMG (scripts/sam2_amg.py) works but flickers between frames, which
shows up as boiling edges in the inpainted region. Instead we:

  1. run SAM2 AMG on the FIRST frame that contains a plausible character,
  2. convert the best candidate masks into interior point prompts,
  3. propagate them with the SAM2 *video* predictor through the whole shot,
  4. union the tracked objects and dilate slightly for the character rim.

Output:
    <out>/mask_<shot>/<frame>.png   255 = regenerate, 0 = keep
    <out>/summary.json              per-shot tracking report

Usage on DGX:
    python sam2_track.py --video in.mp4 --shots shots.json --out /tmp/sam2out
"""
import argparse
import json
import os
import shutil
import traceback

import cv2
import numpy as np

from sam2.build_sam import build_sam2, build_sam2_video_predictor
from sam2.automatic_mask_generator import SAM2AutomaticMaskGenerator

FPS = 30.0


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


def extract_shot_frames(video, shot, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    cap = cv2.VideoCapture(video)
    start = int(round(shot["start"] * FPS))
    end = int(round(shot["end"] * FPS))
    cap.set(cv2.CAP_PROP_POS_FRAMES, start)
    idx = start
    while idx <= end:
        ok, frame = cap.read()
        if not ok:
            break
        cv2.imwrite(
            os.path.join(out_dir, f"{idx:05d}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 95]
        )
        idx += 1
    cap.release()
    return start, idx - 1


def interior_point(mask):
    """Deepest interior pixel of a binary mask (max of the distance transform)."""
    dt = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3)
    if dt.max() <= 0:
        return None
    y, x = np.unravel_index(int(np.argmax(dt)), dt.shape)
    return float(x), float(y)


def pick_candidates(frame_bgr, amg, min_score, max_objects):
    """Return a list of (score, mask) for the best distinct character blobs."""
    masks = amg.generate(frame_bgr)
    scored = []
    for m in masks:
        s, _ = character_score(m["segmentation"], frame_bgr)
        if s >= min_score:
            scored.append((s, m["segmentation"].astype(np.uint8)))
    scored.sort(key=lambda t: -t[0])

    kept = []
    union = np.zeros(frame_bgr.shape[:2], np.uint8)
    for s, seg in scored:
        inter = int((union.astype(bool) & seg.astype(bool)).sum())
        if inter > 0.55 * max(1, int(seg.sum())):
            continue
        union |= seg
        kept.append((s, seg))
        if len(kept) >= max_objects:
            break
    return kept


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
    ap.add_argument("--max-objects", type=int, default=2)
    ap.add_argument("--init-scan", type=int, default=12,
                    help="how many leading frames to scan for a character before giving up")
    ap.add_argument("--only-shot", type=int, default=None)
    ap.add_argument("--keep-frames", action="store_true",
                    help="keep the extracted jpeg frames (SAM2 needs them as the video dir)")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    with open(args.shots) as fh:
        shots = json.load(fh)
    if args.only_shot is not None:
        shots = [s for s in shots if s["id"] == args.only_shot]

    print("loading SAM2 models...", flush=True)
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
    predictor = build_sam2_video_predictor(
        args.config, args.model, device=args.device, apply_postprocessing=False
    )
    print("models ready", flush=True)

    summary = []
    for shot in shots:
        sid = shot["id"]
        frame_dir = os.path.join(args.out, f"shot_{sid:03d}")
        mask_dir = os.path.join(args.out, f"mask_{sid:03d}")
        os.makedirs(mask_dir, exist_ok=True)
        if os.path.isdir(frame_dir):
            shutil.rmtree(frame_dir)
        start, end = extract_shot_frames(args.video, shot, frame_dir)
        files = sorted(os.listdir(frame_dir))
        entry = {"shot": sid, "start": shot["start"], "end": shot["end"],
                 "frames": len(files), "objects": 0, "init_frame": None}
        print(f"\n=== shot {sid}: {len(files)} frames ({shot['start']}-{shot['end']}s)",
              flush=True)

        if not files:
            summary.append(entry)
            continue

        try:
            # --- 1. find an init frame with a character -------------------------
            init_local = None
            prompts = []
            for li in range(min(args.init_scan, len(files))):
                frame = cv2.imread(os.path.join(frame_dir, files[li]))
                cands = pick_candidates(frame, amg, args.min_score, args.max_objects)
                if cands:
                    init_local = li
                    prompts = cands
                    break
            if init_local is None:
                print("  no character found, skipping", flush=True)
                summary.append(entry)
                if not args.keep_frames:
                    shutil.rmtree(frame_dir, ignore_errors=True)
                continue

            print(f"  init frame local={init_local} ({files[init_local]}) "
                  f"candidates={[(round(s,3)) for s, _ in prompts]}", flush=True)

            # --- 2. propagate with the video predictor --------------------------
            state = predictor.init_state(video_path=frame_dir)
            for obj_id, (_s, seg) in enumerate(prompts, start=1):
                pt = interior_point(seg)
                if pt is None:
                    continue
                predictor.add_new_points_or_box(
                    state,
                    frame_idx=init_local,
                    obj_id=obj_id,
                    points=np.array([[pt[0], pt[1]]], dtype=np.float32),
                    labels=np.array([1], dtype=np.int32),
                )
            entry["objects"] = len(prompts)
            entry["init_frame"] = files[init_local]

            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
            for fidx, obj_ids, mask_logits in predictor.propagate_in_video(state):
                union = np.zeros(mask_logits.shape[-2:], np.uint8)
                arr = mask_logits.detach().cpu().numpy()
                for oi in range(arr.shape[0]):
                    m = arr[oi]
                    while m.ndim > 2:
                        m = m[0]
                    union |= (m > 0.0).astype(np.uint8)
                union = cv2.dilate(union, kernel, iterations=1)
                name = files[fidx] if fidx < len(files) else f"{fidx:05d}.jpg"
                cv2.imwrite(
                    os.path.join(mask_dir, os.path.splitext(name)[0] + ".png"), union * 255
                )
            predictor.reset_state(state)

            areas = []
            for f in sorted(os.listdir(mask_dir)):
                m = cv2.imread(os.path.join(mask_dir, f), 0)
                if m is not None:
                    areas.append(float(m.mean()) / 255.0)
            if areas:
                entry["mask_area_mean"] = round(float(np.mean(areas)), 4)
                entry["mask_area_max"] = round(float(np.max(areas)), 4)
                entry["mask_area_zero_frames"] = int(sum(1 for a in areas if a < 0.001))
            print(f"  tracked objects={entry['objects']} "
                  f"area mean={entry.get('mask_area_mean')} max={entry.get('mask_area_max')}",
                  flush=True)
        except Exception:
            traceback.print_exc()
            print(f"  shot {sid} FAILED", flush=True)

        with open(os.path.join(args.out, "summary.json"), "w") as fh:
            json.dump(summary, fh, indent=1)
        summary.append(entry)

    with open(os.path.join(args.out, "summary.json"), "w") as fh:
        json.dump(summary, fh, indent=1)
    print("\nALL DONE", flush=True)


if __name__ == "__main__":
    main()
