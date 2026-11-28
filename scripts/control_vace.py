"""Negative control for the VACE render.

A VACE render that ignores its prompt and reference images would simply
reproduce the source frames (the masked region gets inpainted from context
that already contains the old character). Two controls distinguish the two:

  * PROMPT CONTROL -- render with an EMPTY prompt. If the model still paints
    the red-haired woman, it is copying the input, not following the prompt.

  * REFERENCE CONTROL -- render with a neutral/black reference image. If the
    output still looks like the girl, the reference is being ignored.

Both are cheap (a single short shot) and each one has a measurable signal:
the mean colour of the masked region, and whether the output's masked region
still matches the source character's hue distribution.

Usage:
    python control_vace.py --frames-dir D --masks-dir D --out-dir D \
        --ref A --ref B [--empty-prompt]
"""
import argparse
import json
import os
import sys
import time
import uuid

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vace_render import build_graph, post_json, wait_for, OUTPUT_ROOT  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames-dir", required=True)
    ap.add_argument("--masks-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--ref", required=True)
    ap.add_argument("--ref2", default="")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--frames", type=int, default=17)
    ap.add_argument("--width", type=int, default=832)
    ap.add_argument("--height", type=int, default=416)
    ap.add_argument("--steps", type=int, default=15)
    ap.add_argument("--base-model",
                    default="WanVideo/Wan2_1-T2V-1_3B_bf16.safetensors")
    ap.add_argument("--vace-model",
                    default="WanVideo/Wan2_1-VACE_module_1_3B_bf16.safetensors")
    ap.add_argument("--tag", default="control")
    args = ap.parse_args()

    refs = [r for r in (args.ref, args.ref2) if r]
    graph = build_graph(args.frames_dir, args.masks_dir, args.frames, refs,
                        args.width, args.height, args.steps, 6.0, 8.0, 7,
                        1.0, args.prompt, args.base_model, args.vace_model,
                        "wan_2_1_vae.safetensors",
                        "umt5-xxl-enc-fp8_e4m3fn.safetensors", 0,
                        "ctrl/%s" % args.tag, args.frames)
    res = post_json("/prompt", {"prompt": graph, "client_id": uuid.uuid4().hex})
    pid = res["prompt_id"]
    print("prompt", pid, flush=True)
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
    print("elapsed=%.1fs outputs=%s" % (time.time() - t0, files), flush=True)
    print(json.dumps({"tag": args.tag, "prompt": args.prompt,
                      "refs": refs, "outputs": files}))


if __name__ == "__main__":
    main()
