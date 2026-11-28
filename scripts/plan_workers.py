"""Plan a balanced multi-instance VACE render.

The DGX GPU sits at ~5% utilisation while a VACE chunk samples (the model is
small and the wall-clock is dominated by VAE encode/decode), so several
ComfyUI instances can share the board. This script splits the shot list into
N groups of roughly equal rendered-frame count, so every worker finishes at
about the same time.

Usage:
    python plan_workers.py --shots shots.json --masks /tmp/vacemasks2 \
        --workers 3 --max-frames 49
Prints one line per worker:
    worker 0 -> shots 3,14,19,...  (631 frames)
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vace_render import chunk_frame_names  # noqa: E402


def shot_frames(mask_root, shot):
    frames_src = os.path.join(mask_root, "frames")
    masks_src = os.path.join(mask_root, "mask")
    lo = int(round(shot["start"] * 30))
    hi = int(round(shot["end"] * 30))
    names = []
    for i in range(lo, hi + 1):
        stem = "%05d" % i
        if (os.path.exists(os.path.join(frames_src, stem + ".jpg")) and
                os.path.exists(os.path.join(masks_src, stem + ".png"))):
            names.append(stem)
    return names


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--max-frames", type=int, default=49)
    args = ap.parse_args()

    with open(args.shots) as fh:
        shots = json.load(fh)

    load = []
    for shot in shots:
        names = shot_frames(args.masks, shot)
        if not names:
            continue
        chunks = chunk_frame_names(names, args.max_frames)
        frames = sum(((len(c) - 1) // 4) * 4 + 1 for c in chunks)
        load.append((shot["id"], frames, len(chunks)))

    # longest-processing-time first, then greedy balance
    load.sort(key=lambda t: -t[1])
    groups = [[] for _ in range(args.workers)]
    totals = [0] * args.workers
    for sid, frames, nchunks in load:
        i = totals.index(min(totals))
        groups[i].append((sid, frames, nchunks))
        totals[i] += frames

    total = sum(totals)
    for i, g in enumerate(groups):
        g.sort()
        ids = ",".join(str(s[0]) for s in g)
        print("worker %d -> shots %s  (%d frames, %d chunks)" % (
            i, ids, totals[i], sum(s[2] for s in g)))
    print("total %d frames across %d workers; est %.1f h/worker at 13 s/frame" % (
        total, args.workers, max(totals) * 13.0 / 3600.0))


if __name__ == "__main__":
    main()
