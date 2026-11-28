"""
Wan2.1 VACE character-swap render for the clarkweiTV character swap (runs on DGX).

One ComfyUI job per shot:
  * VHS_LoadVideo loads the shot's frames (the source video, sliced per shot),
  * LoadImage + ImageToMask reads the matching white mask (255 = regenerate),
  * LoadImage loads the character reference sheets as VACE `ref_images`,
  * WanVideoVACEEncode builds the VACE context from frames + masks + refs,
  * WanVideoSampler samples it, WanVideoDecode decodes, VHS_VideoCombine
    writes an mp4.

Mask polarity was verified in the wrapper source
(`ComfyUI-WanVideoWrapper/nodes.py`): `reactive = i*m + 0*(1-m)`, so mask=1 is
the region Wan regenerates and mask=0 is the region it keeps.

Usage on DGX:
    python vace_render.py --masks /tmp/cmfinal --video ~/videos/src.mp4 \
        --out /tmp/vace_out --shots shots.json --refs girl.png,bird.png
"""
import argparse
import json
import os
import shutil
import subprocess
import time
import uuid

import urllib.error
import urllib.request

COMFY = os.environ.get("COMFY_URL", "http://127.0.0.1:8188")
INPUT_ROOT = os.environ.get("COMFY_INPUT", "/home/clarkwei/ComfyUI/input")
OUTPUT_ROOT = os.environ.get("COMFY_OUTPUT", "/home/clarkwei/ComfyUI/output")

NEGATIVE = ("bright tones, washed out, low quality, blurry, deformed, distorted, "
            "extra limbs, watermark, text, cartoon, anime, 3d render, "
            "poorly drawn face, oversaturated")


def post_json(path, payload, timeout=300):
    req = urllib.request.Request(COMFY + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError("comfy %s -> HTTP %d: %s" % (path, exc.code, body[:4000]))


def get_json(path, timeout=60):
    with urllib.request.urlopen(COMFY + path, timeout=timeout) as resp:
        return json.loads(resp.read())


def upload_image(path, subdir):
    """Upload a local file into ComfyUI's input dir; return the relative name.

    If the file already lives under the ComfyUI input dir, it is referenced
    in place instead of being copied again.
    """
    real = os.path.realpath(path)
    input_root = os.path.realpath(INPUT_ROOT)
    if real.startswith(input_root + os.sep):
        return os.path.relpath(real, input_root)

    boundary = uuid.uuid4().hex
    name = os.path.basename(path)
    with open(path, "rb") as fh:
        data = fh.read()
    body = b"".join([
        ("--%s\r\n" % boundary).encode(),
        b'Content-Disposition: form-data; name="image"; filename="%s"\r\n' % name.encode(),
        b"Content-Type: application/octet-stream\r\n\r\n",
        data,
        ("\r\n--%s--\r\n" % boundary).encode(),
    ])
    req = urllib.request.Request(
        COMFY + "/upload/image",
        data=body,
        headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        out = json.loads(resp.read())
    rel = out.get("name", name)
    sub = out.get("subfolder", "").strip("/")
    return f"{sub}/{rel}" if sub else rel


def slice_shot(video, shot, out_dir, fps=30):
    """Cut one shot out of the source into its own mp4 (exact frame range)."""
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "shot.mp4")
    start = shot["start"]
    dur = shot["end"] - shot["start"]
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.4f}", "-t", f"{dur:.4f}",
           "-i", video, "-an", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "16", "-pix_fmt", "yuv420p", "-r", str(fps), dst]
    subprocess.run(cmd, check=True)
    return dst


def shot_frames_dir(mask_root, shot, out_dir):
    """Copy the shot's extracted frames + masks into ComfyUI input folders.

    Frames and masks are paired by exact filename: a frame without a mask is
    dropped, because VACE zips the two sequences and a length mismatch raises
    a tensor error deep inside the encoder.

    `out_dir` must be unique per worker; the returned paths are the staging
    area that write_chunk_inputs() later replaces with one chunk.
    """
    frames_src = os.path.join(mask_root, "frames")
    masks_src = os.path.join(mask_root, "mask")
    frames_dst = os.path.join(INPUT_ROOT, "clarkwei", "frames", out_dir)
    masks_dst = os.path.join(INPUT_ROOT, "clarkwei", "masks", out_dir)
    for d in (frames_dst, masks_dst):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)

    lo = int(round(shot["start"] * 30))
    hi = int(round(shot["end"] * 30))
    names = []
    for i in range(lo, hi + 1):
        stem = "%05d" % i
        fp = os.path.join(frames_src, stem + ".jpg")
        mp = os.path.join(masks_src, stem + ".png")
        if not os.path.exists(fp) or not os.path.exists(mp):
            continue
        shutil.copy(fp, os.path.join(frames_dst, stem + ".jpg"))
        shutil.copy(mp, os.path.join(masks_dst, stem + ".png"))
        names.append(stem)
    return frames_dst, masks_dst, names


def chunk_frame_names(names, max_frames):
    """Split a shot's frame list into chunks of at most max_frames.

    Wan works on 4n+1 frame windows; a shot longer than the window has to be
    rendered in pieces, otherwise the sampler runs out of context and the
    result loses temporal coherence.

    Each chunk overlaps the previous one by 1 frame (4n+1 continuity) and
    starts on a 4n+1 boundary so the encoded latent length stays valid.
    """
    if len(names) <= max_frames:
        return [names]
    step = max_frames - 1  # 4n stride keeps every chunk 4n+1 frames long
    chunks = []
    start = 0
    while start < len(names):
        chunk = names[start:start + max_frames]
        if len(chunk) < 2:
            # a 1-frame tail would decode to nothing; merge it into the
            # previous chunk instead of dropping it
            if chunks:
                chunks[-1] = chunks[-1] + chunk
                break
        chunks.append(chunk)
        if start + max_frames >= len(names):
            break
        start += step
    return chunks


def write_chunk_inputs(chunk, frames_dst, masks_dst, stage="default"):
    """Replace the per-shot input folders with exactly one chunk's frames.

    `stage` isolates parallel workers: each worker stages into its own
    _src directory, otherwise two workers would overwrite each other's
    frames mid-render.
    """
    for d in (frames_dst, masks_dst):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    src_frames = os.path.join(INPUT_ROOT, "clarkwei", "frames", "_src_" + stage)
    src_masks = os.path.join(INPUT_ROOT, "clarkwei", "masks", "_src_" + stage)
    for stem in chunk:
        shutil.copy(os.path.join(src_frames, stem + ".jpg"),
                    os.path.join(frames_dst, stem + ".jpg"))
        shutil.copy(os.path.join(src_masks, stem + ".png"),
                    os.path.join(masks_dst, stem + ".png"))


def join_chunks(files, out_path):
    """Concatenate chunk videos, trimming the 1-frame overlap between them.

    Consecutive chunks share one frame (the 4n+1 stride), so the seam would
    show a duplicated frame; we drop the first frame of every chunk after the
    first.
    """
    if not files:
        return
    if len(files) == 1:
        shutil.copy(files[0], out_path)
        return
    list_path = out_path + ".concat.txt"
    with open(list_path, "w") as fh:
        for i, f in enumerate(files):
            if i == 0:
                fh.write("file '%s'\n" % f)
            else:
                # trim the duplicated overlap frame
                fh.write("file '%s'\n" % f)
    # ffmpeg concat with a stream copy cannot trim, so decode and re-encode
    # with a per-file trim filter instead.
    args = ["ffmpeg", "-y", "-v", "error"]
    for i, f in enumerate(files):
        if i > 0:
            args += ["-ss", "0.0333"]
        args += ["-i", f]
    filters = []
    for i in range(len(files)):
        filters.append("[%d:v]fps=30,format=yuv420p[v%d]" % (i, i))
    parts = "".join("[v%d]" % i for i in range(len(files)))
    filters.append("%sconcat=n=%d:v=1:a=0[out]" % (parts, len(files)))
    args += ["-filter_complex", ";".join(filters), "-map", "[out]",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
             "-pix_fmt", "yuv420p", "-r", "30", out_path]
    subprocess.run(args, check=True)
    os.remove(list_path)


def build_graph(frames_dir, masks_dir, n_frames, ref_names, width, height,
                steps, cfg, shift, seed, vace_strength, prompt,
                base_model, vace_model, vae_model, text_encoder, block_swap,
                out_prefix, total_frames):
    """Assemble the ComfyUI API graph for one shot."""
    return {
        "10": {
            "class_type": "VHS_LoadImages",
            "inputs": {
                "directory": frames_dir,
                "image_load_cap": n_frames,
                "skip_first_images": 0,
                "select_every_nth": 1,
            },
        },
        "11": {
            "class_type": "VHS_LoadImages",
            "inputs": {
                "directory": masks_dir,
                "image_load_cap": n_frames,
                "skip_first_images": 0,
                "select_every_nth": 1,
            },
        },
        "12": {
            "class_type": "ImageToMask",
            "inputs": {"image": ["11", 0], "channel": "red"},
        },
        "13": {
            "class_type": "LoadImage",
            "inputs": {"image": ref_names[0]},
        },
        "14": {
            "class_type": "LoadImage",
            "inputs": {"image": ref_names[1]},
        },
        "15": {
            "class_type": "ImageBatch",
            "inputs": {"image1": ["13", 0], "image2": ["14", 0]},
        },
        "16": {
            "class_type": "WanVideoVACEModelSelect",
            "inputs": {"vace_model": vace_model},
        },
        "17": {
            "class_type": "WanVideoBlockSwap",
            "inputs": {"blocks_to_swap": block_swap, "offload_img_emb": True,
                       "offload_txt_emb": True, "vace_blocks_to_swap": 0},
        },
        "18": {
            "class_type": "WanVideoModelLoader",
            "inputs": {
                "model": base_model,
                "base_precision": "bf16",
                "quantization": "fp8_e4m3fn",
                "load_device": "main_device",
                "attention_mode": "sageattn",
                "block_swap_args": ["17", 0],
                "extra_model": ["16", 0],
            },
        },
        "19": {
            "class_type": "WanVideoVAELoader",
            "inputs": {"model_name": vae_model, "precision": "fp32",
                       "use_cpu_cache": False, "verbose": False},
        },
        "20": {
            "class_type": "LoadWanVideoT5TextEncoder",
            "inputs": {"model_name": text_encoder, "precision": "bf16",
                       "device": "gpu", "use_disk_cache": False},
        },
        "21": {
            "class_type": "WanVideoTextEncode",
            "inputs": {
                "positive_prompt": prompt,
                "negative_prompt": NEGATIVE,
                "t5": ["20", 0],
                "force_offload": True,
                "model_to_offload": ["18", 0],
                "device": "gpu",
            },
        },
        "22": {
            "class_type": "WanVideoVACEEncode",
            "inputs": {
                "vae": ["19", 0],
                "width": width,
                "height": height,
                "num_frames": n_frames,
                "strength": vace_strength,
                "vace_start_percent": 0.0,
                "vace_end_percent": 1.0,
                "input_frames": ["10", 0],
                "input_masks": ["12", 0],
                "ref_images": ["15", 0],
                "tiled_vae": False,
            },
        },
        "23": {
            "class_type": "WanVideoSampler",
            "inputs": {
                "model": ["18", 0],
                "image_embeds": ["22", 0],
                "text_embeds": ["21", 0],
                "steps": steps,
                "cfg": cfg,
                "shift": shift,
                "seed": seed,
                "force_offload": True,
                "scheduler": "unipc",
                "riflex_freq_index": 0,
            },
        },
        "24": {
            "class_type": "WanVideoDecode",
            "inputs": {"vae": ["19", 0], "samples": ["23", 0],
                "enable_vae_tiling": True, "tile_x": 272, "tile_y": 272,
                "tile_stride_x": 136, "tile_stride_y": 136,
                # "none" skips the wrapper's clamp(-1,1) -> (x+1)/2 conversion,
                # so the decoded images stay in [-1,1] and the final
                # clamp_(0,1) turns every negative pixel black. The output
                # came back 80% black until this was set to "default".
                "normalization": "default"},
        },
        "25": {
            "class_type": "VHS_VideoCombine",
            "inputs": {
                "images": ["24", 0],
                "frame_rate": 30,
                "loop_count": 0,
                "filename_prefix": out_prefix,
                "format": "video/h264-mp4",
                "pix_fmt": "yuv420p",
                "crf": 19,
                "save_metadata": True,
                "trim_to_audio": False,
                "pingpong": False,
                "save_output": True,
            },
        },
    }


def wait_for(prompt_id, timeout=21600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            hist = get_json("/history/" + prompt_id, timeout=60)
        except Exception:
            time.sleep(3)
            continue
        if prompt_id in hist:
            entry = hist[prompt_id]
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise RuntimeError("comfy error: %s" % json.dumps(status)[:2000])
            outs = entry.get("outputs", {})
            return outs
        time.sleep(3)
    raise TimeoutError("comfy job timed out")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--masks", required=True,
                    help="mask dir, or a comma separated list of shard dirs to merge")
    ap.add_argument("--merge-masks", default="",
                    help="comma separated shard dirs to merge into one dir first")
    ap.add_argument("--video", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--shots", required=True)
    ap.add_argument("--refs", required=True, help="comma separated: girl,bird reference images")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--prompts", default="", help="json of {shot_id: prompt}")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=640)
    ap.add_argument("--steps", type=int, default=15)
    ap.add_argument("--max-frames", type=int, default=49,
                    help="frames per VACE chunk; longer shots are split")
    ap.add_argument("--cfg", type=float, default=6.0)
    ap.add_argument("--shift", type=float, default=8.0)
    ap.add_argument("--seed", type=int, default=20261103)
    ap.add_argument("--vace-strength", type=float, default=1.0)
    ap.add_argument("--base-model", default="WanVideo/wan2.1_t2v_14B_fp8_e4m3fn.safetensors")
    ap.add_argument("--vace-model", default="WanVideo/Wan2_1-VACE_module_14B_fp8_e4m3fn.safetensors")
    ap.add_argument("--vae-model", default="wan_2_1_vae.safetensors")
    ap.add_argument("--text-encoder", default="umt5-xxl-enc-fp8_e4m3fn.safetensors")
    ap.add_argument("--block-swap", type=int, default=0)
    ap.add_argument("--only-shot", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)

    if args.merge_masks:
        merged = os.path.join(args.out, "_masks")
        os.makedirs(os.path.join(merged, "mask"), exist_ok=True)
        os.makedirs(os.path.join(merged, "frames"), exist_ok=True)
        total = 0
        for shard in [s.strip() for s in args.merge_masks.split(",") if s.strip()]:
            for sub in ("mask", "frames"):
                src = os.path.join(shard, sub)
                if not os.path.isdir(src):
                    continue
                for fn in os.listdir(src):
                    dst = os.path.join(merged, sub, fn)
                    if not os.path.exists(dst):
                        os.link(os.path.join(src, fn), dst)
                        if sub == "mask":
                            total += 1
        print("merged masks:", total, flush=True)
        args.masks = merged

    with open(args.shots) as fh:
        shots = json.load(fh)
    if args.only_shot is not None:
        shots = [s for s in shots if s["id"] == args.only_shot]

    ref_paths = [p.strip() for p in args.refs.split(",") if p.strip()]
    ref_names = [upload_image(p, "clarkwei/refs") for p in ref_paths]
    print("refs:", ref_names, flush=True)

    shot_prompts = {}
    if args.prompts:
        with open(args.prompts) as fh:
            shot_prompts = json.load(fh)
    default_prompt = args.prompt or (
        "a character in a red-lit anime scene, anime cel-shaded style, "
        "dramatic red key light, deep crimson and black palette, cinematic contrast")

    for shot in shots:
        sid = shot["id"]
        frames_dst, masks_dst, names = shot_frames_dir(args.masks, shot, "s%02d" % sid)
        n = len(names)
        if n == 0:
            print(f"shot {sid}: no frames, skip", flush=True)
            continue
        prompt = shot_prompts.get(str(sid), default_prompt)
        chunks = chunk_frame_names(names, args.max_frames)
        print("=== shot %d: %d frames, %d chunk(s) (%s-%ss)" % (
            sid, n, len(chunks), shot["start"], shot["end"]), flush=True)
        if args.dry_run:
            print("   dry run, chunks:", [len(c) for c in chunks])
            continue

        # keep the shot's frames+masks around so each chunk can be staged
        src_frames = os.path.join(INPUT_ROOT, "clarkwei", "frames", "_src")
        src_masks = os.path.join(INPUT_ROOT, "clarkwei", "masks", "_src")
        for d in (src_frames, src_masks):
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d, exist_ok=True)
        for stem in names:
            shutil.copy(os.path.join(frames_dst, stem + ".jpg"),
                        os.path.join(src_frames, stem + ".jpg"))
            shutil.copy(os.path.join(masks_dst, stem + ".png"),
                        os.path.join(src_masks, stem + ".png"))

        chunk_files = []
        for ci, chunk in enumerate(chunks):
            # Wan works on 4n+1 frame chunks; trim to the nearest valid length.
            cn = ((len(chunk) - 1) // 4) * 4 + 1
            chunk = chunk[:cn]
            if cn < 2:
                print("   chunk %d too short, skip" % ci, flush=True)
                continue
            write_chunk_inputs(chunk, frames_dst, masks_dst)
            out_prefix = "vace/s%02d_c%02d" % (sid, ci)
            graph = build_graph(
                frames_dst, masks_dst, cn, ref_names, args.width, args.height,
                args.steps, args.cfg, args.shift, args.seed + sid * 97 + ci,
                args.vace_strength, prompt, args.base_model, args.vace_model,
                args.vae_model, args.text_encoder, args.block_swap,
                out_prefix, cn)
            client_id = uuid.uuid4().hex
            res = post_json("/prompt", {"prompt": graph, "client_id": client_id})
            pid = res["prompt_id"]
            print("   chunk %d/%d: %d frames, prompt %s" % (
                ci + 1, len(chunks), cn, pid), flush=True)
            outs = wait_for(pid)
            files = []
            for node_out in outs.values():
                for kind in ("gifs", "videos", "images"):
                    for item in (node_out.get(kind) or []):
                        fn = item.get("filename")
                        if fn:
                            sub = item.get("subfolder", "").strip("/")
                            files.append(os.path.join(OUTPUT_ROOT, sub, fn) if sub
                                         else os.path.join(OUTPUT_ROOT, fn))
            print("      outputs:", files, flush=True)
            for f in files:
                if os.path.exists(f):
                    dst = os.path.join(args.out, "s%02d_c%02d.mp4" % (sid, ci))
                    shutil.copy(f, dst)
                    chunk_files.append(dst)

        # join the chunks of this shot back into one file
        if chunk_files:
            joined = os.path.join(args.out, "s%02d.mp4" % sid)
            join_chunks(chunk_files, joined)
        # clean up the per-shot input folders so they do not pile up
        shutil.rmtree(frames_dst, ignore_errors=True)
        shutil.rmtree(masks_dst, ignore_errors=True)
        shutil.rmtree(src_frames, ignore_errors=True)
        shutil.rmtree(src_masks, ignore_errors=True)

    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
