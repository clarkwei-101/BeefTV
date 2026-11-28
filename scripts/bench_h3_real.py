#!/usr/bin/env python3
"""Measure the *production* H3 graph on the DGX with real (uncached) renders.

Why this exists
---------------
``scripts/h3-server-flags.json`` and ``scripts/h3-variants.json`` were both
recorded with a seed that ComfyUI had already executed, so every render came
back ``fully_cached`` — those numbers describe cache hits, not throughput.
The one honest number so far (140–210 s for a 56-frame 768p clip) came from
ComfyUI's own ``history`` timestamps.

This script therefore:
  * takes the timing from ComfyUI's ``history`` timestamps, never a client
    poll loop;
  * uses a **fresh random seed** per render, so the execution cache cannot
    serve the graph;
  * reports the cached-node count next to every duration, so a cached render
    can never be mistaken for a real one;
  * bounds every HTTP call, and runs fully offline from the proxy so the
    measurement is not polluted by the Mac's own load.

Usage:
    python3 scripts/bench_h3_real.py --frames 56 --runs 2
    python3 scripts/bench_h3_real.py --frames 56 --runs 2 --unet minimax_h3_fl2va_pruned_int8_convrot.safetensors
"""
import argparse
import json
import random
import statistics
import time
import urllib.request

COMFY = "http://192.168.1.193:8188"

PROD_GRAPH = {
    "1": {
        "class_type": "UNETLoader",
        "inputs": {
            "unet_name": "minimax_h3_fl2va_pruned_fp8_scaled.safetensors",
            "weight_dtype": "default",
        },
    },
    "2": {
        "class_type": "CLIPLoader",
        "inputs": {
            "clip_name": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
            "type": "minimax",
            "weight_dtype": "default",
        },
    },
    "3": {
        "class_type": "VAELoader",
        "inputs": {"vae_name": "minimax_h3_video_vae_fp16.safetensors"},
    },
    "4": {
        "class_type": "VAELoader",
        "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"},
    },
    "5": {
        "class_type": "MiniMaxH3SigmaShift",
        "inputs": {"model": ["1", 0], "shift_video": 12.0, "shift_audio": 3.0},
    },
    "6": {
        "class_type": "LoraLoaderModelOnly",
        "inputs": {
            "model": ["5", 0],
            "lora_name": "minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors",
            "strength_model": 1.0,
        },
    },
    "7": {
        "class_type": "MiniMaxH3ImageToVideo",
        "inputs": {
            "clip": ["2", 0],
            "vae": ["3", 0],
            "prompt": "",
            "width": 1344,
            "height": 768,
            "length": 56,
        },
    },
    "8": {"class_type": "PrimitiveInt", "inputs": {"value": 0}},
    "9": {"class_type": "RandomNoise", "inputs": {"noise_seed": ["8", 0]}},
    "10": {
        "class_type": "BasicGuider",
        "inputs": {"model": ["6", 0], "conditioning": ["7", 0]},
    },
    "11": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
    "12": {
        "class_type": "BasicScheduler",
        "inputs": {
            "model": ["6", 0],
            "scheduler": "simple",
            "steps": 4,
            "denoise": 1.0,
        },
    },
    "13": {
        "class_type": "SamplerCustomAdvanced",
        "inputs": {
            "noise": ["9", 0],
            "guider": ["10", 0],
            "sampler": ["11", 0],
            "sigmas": ["12", 0],
            "latent_image": ["7", 1],
        },
    },
    "14": {
        "class_type": "VAEDecode",
        "inputs": {"samples": ["13", 0], "vae": ["3", 0]},
    },
    "15": {
        "class_type": "VAEDecodeAudio",
        "inputs": {"samples": ["13", 0], "vae": ["4", 0]},
    },
    "16": {
        "class_type": "CreateVideo",
        "inputs": {"images": ["14", 0], "audio": ["15", 0], "fps": 24},
    },
    "17": {
        "class_type": "SaveVideo",
        "inputs": {
            "video": ["16", 0],
            "filename_prefix": "video/BenchReal",
            "format": "auto",
            "codec": "auto",
        },
    },
}


def http_json(method, path, payload=None, timeout=30):
    url = COMFY + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    return json.loads(body or b"{}")


def graph_for(unet, frames, width, height, seed, steps=4):
    graph = json.loads(json.dumps(PROD_GRAPH))
    graph["1"]["inputs"]["unet_name"] = unet
    graph["7"]["inputs"]["length"] = frames
    graph["7"]["inputs"]["width"] = width
    graph["7"]["inputs"]["height"] = height
    graph["8"]["inputs"]["value"] = seed
    graph["12"]["inputs"]["steps"] = steps
    return graph


def history_span(prompt_id):
    """Return (duration_s, cached_node_count) from ComfyUI's own timestamps."""
    data = http_json("GET", f"/history/{prompt_id}", timeout=60)
    if not data:
        return None, None
    info = data.get(prompt_id) or data[list(data.keys())[0]]
    messages = info.get("status", {}).get("messages", [])
    stamps = []
    cached = 0
    for msg in messages:
        if not isinstance(msg, list) or len(msg) < 2 or not isinstance(msg[1], dict):
            continue
        payload = msg[1]
        if "timestamp" in payload:
            stamps.append(payload["timestamp"])
        if "nodes" in payload:
            cached = len(payload["nodes"])
    if len(stamps) < 2:
        return None, cached
    return (max(stamps) - min(stamps)) / 1000.0, cached


def wait_for(prompt_id, deadline_s=1800):
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        try:
            data = http_json("GET", f"/history/{prompt_id}", timeout=30)
        except Exception:
            time.sleep(5)
            continue
        if data:
            return True
        time.sleep(5)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=56)
    ap.add_argument("--width", type=int, default=1344)
    ap.add_argument("--height", type=int, default=768)
    ap.add_argument("--steps", type=int, default=4)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--unet", default="minimax_h3_fl2va_pruned_fp8_scaled.safetensors")
    ap.add_argument("--out", default="/tmp/h3-real-bench.json")
    args = ap.parse_args()

    results = []
    for run in range(args.runs):
        seed = random.randint(1, 2**31 - 1)
        graph = graph_for(args.unet, args.frames, args.width, args.height, seed, args.steps)
        client_id = f"bench-real-{int(time.time())}-{run}"
        print(f"[run {run}] seed={seed} frames={args.frames} unet={args.unet}", flush=True)
        resp = http_json("POST", "/prompt", {"prompt": graph, "client_id": client_id}, timeout=60)
        prompt_id = resp["prompt_id"]
        ok = wait_for(prompt_id)
        if not ok:
            print(f"[run {run}] TIMED OUT waiting for {prompt_id}", flush=True)
            results.append({"run": run, "seed": seed, "status": "timeout"})
            continue
        duration, cached = history_span(prompt_id)
        print(
            f"[run {run}] {prompt_id} duration={duration}s cached_nodes={cached}",
            flush=True,
        )
        results.append(
            {
                "run": run,
                "seed": seed,
                "prompt_id": prompt_id,
                "duration_s": duration,
                "cached_nodes": cached,
                "status": "success",
            }
        )

    real = [r["duration_s"] for r in results if r.get("status") == "success" and r.get("duration_s")]
    summary = {
        "unet": args.unet,
        "frames": args.frames,
        "size": f"{args.width}x{args.height}",
        "steps": args.steps,
        "runs": results,
        "median_s": statistics.median(real) if real else None,
        "min_s": min(real) if real else None,
        "max_s": max(real) if real else None,
    }
    with open(args.out, "w") as fh:
        json.dump(summary, fh, indent=2)
    print("SUMMARY " + json.dumps({k: summary[k] for k in ("unet", "frames", "median_s", "min_s", "max_s")}), flush=True)


if __name__ == "__main__":
    main()
