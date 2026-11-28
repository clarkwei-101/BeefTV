"""Isolate which VACE input breaks the render.

Symptom under investigation: the VACE output is almost entirely black
(80% of pixels below value 20) and the UNMASKED region also changes, which
means VACE is not preserving the background at all.

This script renders the same short shot with one input varied at a time:
  * full     -- frames + masks + ref images + prompt
  * norefs   -- frames + masks, no ref images
  * nomask   -- frames only (no mask): plain T2V, tells us the base model
                works at all
  * empty    -- frames + masks + empty prompt (negative control)

Then it reports, for each variant, the fraction of dark pixels and the
mean abs difference against the source INSIDE and OUTSIDE the mask.

Usage:
    python diagnose_vace.py --frames-dir D --masks-dir D
"""
import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vace_render import build_graph, post_json, wait_for, OUTPUT_ROOT  # noqa: E402


def render(graph, tag):
    res = post_json("/prompt", {"prompt": graph, "client_id": uuid.uuid4().hex})
    pid = res["prompt_id"]
    print("  [%s] prompt %s" % (tag, pid), flush=True)
    t0 = time.time()
    outs = wait_for(pid, timeout=3600)
    files = []
    for node_out in outs.values():
        for kind in ("gifs", "videos", "images"):
            for item in (node_out.get(kind) or []):
                fn = item.get("filename")
                if fn:
                    sub = item.get("subfolder", "").strip("/")
                    files.append(os.path.join(OUTPUT_ROOT, sub, fn)
                                 if sub else os.path.join(OUTPUT_ROOT, fn))
    print("  [%s] %.0fs -> %s" % (tag, time.time() - t0, files), flush=True)
    return files


def analyse(video, frames_dir, masks_dir):
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", video,
                        "-fps_mode", "passthrough", os.path.join(td, "o_%05d.png")],
                       check=True)
        outs = sorted(os.listdir(td))
        o = cv2.imread(os.path.join(td, outs[len(outs) // 2]))
        s = cv2.imread(os.path.join(frames_dir, "00000.jpg"))
        m = cv2.imread(os.path.join(masks_dir, "00000.png"), 0)
        if o is None or s is None or m is None:
            return None
        s = cv2.resize(s, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_AREA)
        m = cv2.resize(m, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_NEAREST)
        mb = m > 127
        d = np.abs(s.astype(np.float32) - o.astype(np.float32)).mean(axis=2)
        return {
            "dark_frac": float((o.max(axis=2) < 20).mean()),
            "out_meanBGR": [round(float(v), 1) for v in o.reshape(-1, 3).mean(axis=0)],
            "in_diff": float(d[mb].mean()) if mb.any() else -1,
            "out_diff": float(d[~mb].mean()) if (~mb).any() else -1,
        }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames-dir", required=True)
    ap.add_argument("--masks-dir", required=True)
    ap.add_argument("--ref", default="girl_threeview.jpg")
    ap.add_argument("--ref2", default="bird_threeview.jpg")
    ap.add_argument("--frames", type=int, default=17)
    ap.add_argument("--width", type=int, default=832)
    ap.add_argument("--height", type=int, default=416)
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--base-model",
                    default="WanVideo/Wan2_1-T2V-1_3B_bf16.safetensors")
    ap.add_argument("--vace-model",
                    default="WanVideo/Wan2_1-VACE_module_1_3B_bf16.safetensors")
    args = ap.parse_args()

    prompt = ("a young anime woman with vivid crimson-red hair, wearing a "
              "navy-blue tech bodysuit. anime cel-shaded style, red key light")

    def base_graph(refs):
        return build_graph(args.frames_dir, args.masks_dir, args.frames, refs,
                           args.width, args.height, args.steps, 6.0, 8.0, 5,
                           1.0, prompt, args.base_model, args.vace_model,
                           "wan_2_1_vae.safetensors",
                           "umt5-xxl-enc-fp8_e4m3fn.safetensors", 0,
                           "diag/try", args.frames)

    results = {}

    variants = {}
    variants["full"] = base_graph([args.ref, args.ref2])

    g = base_graph([args.ref, args.ref2])
    del g["13"], g["14"], g["15"]
    g["22"]["inputs"].pop("ref_images")
    variants["norefs"] = g

    g = base_graph([args.ref, args.ref2])
    del g["11"], g["12"]
    g["22"]["inputs"].pop("input_masks")
    variants["nomask"] = g

    g = base_graph([args.ref, args.ref2])
    g["21"]["inputs"]["positive_prompt"] = ""
    variants["empty"] = g

    for tag, graph in variants.items():
        try:
            files = render(graph, tag)
            if files and os.path.exists(files[0]):
                a = analyse(files[0], args.frames_dir, args.masks_dir)
                results[tag] = a
                print("  [%s] %s" % (tag, json.dumps(a)), flush=True)
        except Exception as exc:  # noqa: BLE001
            print("  [%s] FAILED: %s" % (tag, exc), flush=True)

    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
