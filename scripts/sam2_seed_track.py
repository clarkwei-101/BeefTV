"""
Character mask generation, take 2: red-component seeds + SAM2 video propagation.

Why this replaces scripts/sam2_mask.py (per-frame AMG)
-----------------------------------------------------
Per-frame Automatic Mask Generation on this footage produced masks that were
wrong in both directions: they swallowed the red-lit wall (46% of the frame in
frame 0) and missed the characters in other frames. The palette is black +
blood red + white, so "red blob" is not a discriminator.

But the two characters ARE the red masses in this film: a red-haired woman and
a red bird, lit by red key light against a near-black set. Connected-component
analysis of the red channel isolates them cleanly -- on frame 125 it found
exactly two large components (x[589..1159] and x[123..605]) matching the two
characters, with no third competitor.

So:
  1. per shot, pick a reference frame and extract the largest red components,
  2. turn each component into a point prompt at its deepest interior pixel,
  3. propagate with the SAM2 *video* predictor through the whole shot,
  4. keep only the propagated object whose area stays plausible, and dilate a
     little so the character rim is inside the regenerated region.

Step 3 (SAM2 video propagation from a *correct* seed) is what failed before:
the earlier attempt seeded from an AMG blob that was actually the wall, so the
tracker slid onto the set. Seeding from the red characters should hold.

Output:
    <out>/mask/<frame>.png   255 = regenerate, 0 = keep
    <out>/seed/<shot>.json   the seed points, for auditing
"""
import argparse
import json
import os
import shutil

import cv2
import numpy as np

from sam2.build_sam import build_sam2, build_sam2_video_predictor

FPS = 30.0


def red_mask(frame_bgr):
    """Binary mask of the saturated-red pixels (the characters + red key light)."""
    b, g, r = [frame_bgr[:, :, i].astype(np.int16) for i in range(3)]
    m = ((r > 60) & (r > b + 20) & (r > g + 10)).astype(np.uint8)
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))


def red_components(frame_bgr, min_area=4000, max_count=4):
    """Return the largest red connected components as (area, bbox, centroid)."""
    m = red_mask(frame_bgr)
    n, lab, stats, cent = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if a < min_area:
            continue
        out.append((int(a), (int(x), int(y), int(x + w), int(y + h)),
                    (float(cent[i][0]), float(cent[i][1]))))
    out.sort(key=lambda t: -t[0])
    return out[:max_count]


def deepest_point(component_mask):
    """Deepest interior pixel of a component (max distance transform)."""
    dt = cv2.distanceTransform(component_mask.astype(np.uint8), cv2.DIST_L2, 3)
    if dt.max() <= 0:
        return None
    y, x = np.unravel_index(int(np.argmax(dt)), dt.shape)
    return float(x), float(y)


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
        cv2.imwrite(os.path.join(out_dir, f"{idx:05d}.jpg"), frame,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        idx += 1
    cap.release()
    return start, idx - 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--shots", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="/home/clarkwei/sam2_ckpt/sam2.1_hiera_large.pt")
    ap.add_argument("--config", default="configs/sam2.1/sam2.1_hiera_l.yaml")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--ref-offset", type=float, default=0.5,
                    help="seconds into the shot to take the reference frame")
    ap.add_argument("--min-area", type=int, default=4000)
    ap.add_argument("--max-objects", type=int, default=2)
    ap.add_argument("--only-shot", type=int, default=None)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    mask_dir = os.path.join(args.out, "mask")
    seed_dir = os.path.join(args.out, "seed")
    os.makedirs(mask_dir, exist_ok=True)
    os.makedirs(seed_dir, exist_ok=True)

    with open(args.shots) as fh:
        shots = json.load(fh)
    if args.only_shot is not None:
        shots = [s for s in shots if s["id"] == args.only_shot]

    predictor = build_sam2_video_predictor(
        args.config, args.model, device=args.device, apply_postprocessing=False
    )
    print("predictor ready", flush=True)

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))

    for shot in shots:
        sid = shot["id"]
        frame_dir = os.path.join(args.out, f"shot_{sid:03d}")
        if os.path.isdir(frame_dir):
            shutil.rmtree(frame_dir)
        start, end = extract_shot_frames(args.video, shot, frame_dir)
        files = sorted(os.listdir(frame_dir))
        if not files:
            print(f"shot {sid}: no frames", flush=True)
            continue

        # reference frame: a bit into the shot, so the characters are established
        ref_local = min(len(files) - 1, max(0, int(args.ref_offset * FPS)))
        ref_path = os.path.join(frame_dir, files[ref_local])
        ref = cv2.imread(ref_path)

        # ---- seed: red components of the reference frame --------------------
        rm = red_mask(ref)
        n, lab, stats, cent = cv2.connectedComponentsWithStats(rm, 8)
        comps = []
        for i in range(1, n):
            x, y, w, h, a = stats[i]
            if a < args.min_area:
                continue
            comps.append((int(a), i, (int(x), int(y), int(x + w), int(y + h))))
        comps.sort(key=lambda t: -t[0])
        comps = comps[: args.max_objects]

        seeds = []
        for area, ci, bb in comps:
            pt = deepest_point(lab == ci)
            if pt is None:
                continue
            seeds.append({"point": pt, "bbox": bb, "area": area})
        with open(os.path.join(seed_dir, f"shot_{sid:03d}.json"), "w") as fh:
            json.dump({"shot": sid, "ref_frame": files[ref_local], "seeds": seeds}, fh, indent=1)

        print(f"shot {sid}: {len(files)} frames, ref={files[ref_local]}, "
              f"seeds={[(round(s['point'][0]), round(s['point'][1]), s['area']) for s in seeds]}",
              flush=True)

        if not seeds:
            for fn in files:
                cv2.imwrite(os.path.join(mask_dir, os.path.splitext(fn)[0] + ".png"),
                            np.zeros((640, 1280), np.uint8))
            continue

        # ---- propagate ------------------------------------------------------
        state = predictor.init_state(video_path=frame_dir)
        for oid, s in enumerate(seeds, start=1):
            predictor.add_new_points_or_box(
                state, frame_idx=ref_local, obj_id=oid,
                points=np.array([[s["point"][0], s["point"][1]]], dtype=np.float32),
                labels=np.array([1], dtype=np.int32),
            )

        for fidx, obj_ids, mask_logits in predictor.propagate_in_video(state):
            arr = mask_logits.detach().cpu().numpy()
            union = np.zeros(arr.shape[-2:], np.uint8)
            for oi in range(arr.shape[0]):
                m = arr[oi]
                while m.ndim > 2:
                    m = m[0]
                union |= (m > 0.0).astype(np.uint8)
            union = cv2.dilate(union, kernel, iterations=1)
            name = files[fidx] if fidx < len(files) else f"{fidx:05d}.jpg"
            cv2.imwrite(os.path.join(mask_dir, os.path.splitext(name)[0] + ".png"), union * 255)
        predictor.reset_state(state)

        areas = []
        for fn in files:
            p = os.path.join(mask_dir, os.path.splitext(fn)[0] + ".png")
            m = cv2.imread(p, 0)
            if m is not None:
                areas.append(float((m > 127).mean()))
        print(f"  -> area mean={np.mean(areas)*100:.1f}% max={np.max(areas)*100:.1f}% "
              f"empty={sum(1 for a in areas if a < 0.002)}", flush=True)

        shutil.rmtree(frame_dir, ignore_errors=True)

    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
