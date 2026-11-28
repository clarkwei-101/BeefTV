"""
Benchmark one VACE config on DGX so we can pick a feasible render setup.

Usage:
    python bench_vace.py --base-model X --vace-model Y --width W --height H \
        --steps N --frames N
Prints total wall time and seconds per frame.
"""
import argparse
import json
import os
import time
import uuid

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vace_render import build_graph, post_json, wait_for, get_json, COMFY, OUTPUT_ROOT  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-model", required=True)
    ap.add_argument("--vace-model", required=True)
    ap.add_argument("--width", type=int, default=832)
    ap.add_argument("--height", type=int, default=416)
    ap.add_argument("--steps", type=int, default=15)
    ap.add_argument("--cfg", type=float, default=6.0)
    ap.add_argument("--shift", type=float, default=8.0)
    ap.add_argument("--frames", type=int, default=33)
    ap.add_argument("--frames-dir", default="/home/clarkwei/ComfyUI/input/clarkwei/frames/s00")
    ap.add_argument("--masks-dir", default="/home/clarkwei/ComfyUI/input/clarkwei/masks/s00")
    ap.add_argument("--refs", default="girl_threeview.jpg,bird_threeview.jpg")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    ref_names = [r for r in args.refs.split(",") if r]
    graph = build_graph(args.frames_dir, args.masks_dir, args.frames, ref_names,
                        args.width, args.height, args.steps, args.cfg, args.shift,
                        args.seed, 1.0, "bench prompt", args.base_model,
                        args.vace_model, "wan_2_1_vae.safetensors",
                        "umt5-xxl-enc-fp8_e4m3fn.safetensors", 0, "bench/try", args.frames)
    t0 = time.time()
    res = post_json("/prompt", {"prompt": graph, "client_id": uuid.uuid4().hex})
    pid = res["prompt_id"]
    print("prompt", pid, flush=True)
    wait_for(pid, timeout=7200)
    dt = time.time() - t0
    print("RESULT total=%.1fs frames=%d per_frame=%.2fs steps=%d res=%dx%d" % (
        dt, args.frames, dt / args.frames, args.steps, args.width, args.height),
        flush=True)


if __name__ == "__main__":
    main()
