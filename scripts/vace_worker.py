"""Run one VACE chunk against a specific ComfyUI instance.

`vace_render.py` renders shot by shot on one instance. This wrapper renders a
single shot (or chunk) against an arbitrary ComfyUI URL so several workers
can share the DGX GPU -- the GPU sits at ~5% utilisation during sampling, so
two instances roughly halve the wall time.

Usage:
    COMFY_URL=http://127.0.0.1:8189 python vace_worker.py --shot 3 ...
"""
import argparse
import json
import os
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vace_render as vr  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shot", type=int, required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--shots", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--refs", required=True)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--prompts", default="")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=640)
    ap.add_argument("--steps", type=int, default=15)
    ap.add_argument("--max-frames", type=int, default=49)
    ap.add_argument("--cfg", type=float, default=6.0)
    ap.add_argument("--shift", type=float, default=8.0)
    ap.add_argument("--seed", type=int, default=20261103)
    ap.add_argument("--vace-strength", type=float, default=1.0)
    ap.add_argument("--base-model",
                    default="WanVideo/Wan2_1-T2V-1_3B_bf16.safetensors")
    ap.add_argument("--vace-model",
                    default="WanVideo/Wan2_1-VACE_module_1_3B_bf16.safetensors")
    ap.add_argument("--vae-model", default="wan_2_1_vae.safetensors")
    ap.add_argument("--text-encoder", default="umt5-xxl-enc-fp8_e4m3fn.safetensors")
    ap.add_argument("--block-swap", type=int, default=0)
    ap.add_argument("--stage", default="w0",
                    help="unique staging name; parallel workers must differ")
    args = ap.parse_args()

    with open(args.shots) as fh:
        shots = json.load(fh)
    shot = [s for s in shots if s["id"] == args.shot][0]

    shot_prompts = {}
    if args.prompts:
        with open(args.prompts) as fh:
            shot_prompts = json.load(fh)
    default_prompt = args.prompt or (
        "a character in a red-lit anime scene, anime cel-shaded style, "
        "dramatic red key light, deep crimson and black palette, cinematic contrast")
    prompt = shot_prompts.get(str(args.shot), default_prompt)

    os.makedirs(args.out, exist_ok=True)
    ref_names = [vr.upload_image(p.strip(), "clarkwei/refs")
                 for p in args.refs.split(",") if p.strip()]

    frames_dst, masks_dst, names = vr.shot_frames_dir(args.masks, shot,
                                                      "w%s%02d" % (args.stage, args.shot))
    if not names:
        print("shot %d: no frames" % args.shot, flush=True)
        return

    src_frames = os.path.join(vr.INPUT_ROOT, "clarkwei", "frames", "_src_" + args.stage)
    src_masks = os.path.join(vr.INPUT_ROOT, "clarkwei", "masks", "_src_" + args.stage)
    for d in (src_frames, src_masks):
        os.makedirs(d, exist_ok=True)
    for stem in names:
        shutil_copy(os.path.join(frames_dst, stem + ".jpg"),
                    os.path.join(src_frames, stem + ".jpg"))
        shutil_copy(os.path.join(masks_dst, stem + ".png"),
                    os.path.join(src_masks, stem + ".png"))

    chunks = vr.chunk_frame_names(names, args.max_frames)
    print("shot %d: %d frames, %d chunk(s)" % (args.shot, len(names), len(chunks)),
          flush=True)

    chunk_files = []
    for ci, chunk in enumerate(chunks):
        cn = ((len(chunk) - 1) // 4) * 4 + 1
        chunk = chunk[:cn]
        if cn < 2:
            continue
        vr.write_chunk_inputs(chunk, frames_dst, masks_dst, args.stage)
        graph = vr.build_graph(
            frames_dst, masks_dst, cn, ref_names, args.width, args.height,
            args.steps, args.cfg, args.shift, args.seed + args.shot * 97 + ci,
            args.vace_strength, prompt, args.base_model, args.vace_model,
            args.vae_model, args.text_encoder, args.block_swap,
            "vace/s%02d_c%02d" % (args.shot, ci), cn)
        res = vr.post_json("/prompt", {"prompt": graph, "client_id": uuid.uuid4().hex})
        pid = res["prompt_id"]
        t0 = time.time()
        print("  chunk %d/%d: %d frames prompt=%s" % (ci + 1, len(chunks), cn, pid),
              flush=True)
        outs = vr.wait_for(pid)
        files = []
        for node_out in outs.values():
            for kind in ("gifs", "videos", "images"):
                for item in (node_out.get(kind) or []):
                    fn = item.get("filename")
                    if fn:
                        sub = item.get("subfolder", "").strip("/")
                        files.append(os.path.join(vr.OUTPUT_ROOT, sub, fn)
                                     if sub else os.path.join(vr.OUTPUT_ROOT, fn))
        print("  chunk %d done in %.0fs -> %s" % (ci, time.time() - t0, files),
              flush=True)
        for f in files:
            if os.path.exists(f):
                dst = os.path.join(args.out, "s%02d_c%02d.mp4" % (args.shot, ci))
                shutil_copy(f, dst)
                chunk_files.append(dst)

    if chunk_files:
        vr.join_chunks(chunk_files, os.path.join(args.out, "s%02d.mp4" % args.shot))
        print("shot %d joined -> s%02d.mp4" % (args.shot, args.shot), flush=True)
    print("SHOT_DONE %d" % args.shot, flush=True)


def shutil_copy(src, dst):
    import shutil
    shutil.copy(src, dst)


if __name__ == "__main__":
    main()
