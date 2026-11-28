#!/usr/bin/env python3
"""Compare the H3 turbo-LoRA path against the plain (no-LoRA, 30-step) path.

The proxy routes ``minimax-h3`` (the default catalog entry) to
``turbo_mode="off"`` with 30 sampler steps, while ``minimax-h3-fast`` uses the
4-step 768p turbo LoRA. That makes the *default* model the slowest one in the
catalog, which is the opposite of what a user expects from the model whose
name carries no suffix.

This script measures both on the same graph shape with a fresh seed per run,
taking the timing from ComfyUI's own ``history`` timestamps.

Usage:
    python3 scripts/bench_h3_turbo_vs_plain.py --frames 141 --runs 2
"""
import argparse
import json
import random
import statistics
import time
import urllib.request

COMFY = "http://192.168.1.193:8188"

TURBO_LORA = "minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors"
TURBO_LORA_8 = "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"


def base_graph(unet, clip, frames, width, height, seed):
    return {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": unet, "weight_dtype": "default"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": clip, "type": "minimax", "weight_dtype": "default"},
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
        "7": {
            "class_type": "MiniMaxH3ImageToVideo",
            "inputs": {
                "clip": ["2", 0],
                "vae": ["3", 0],
                "prompt": "",
                "width": width,
                "height": height,
                "length": frames,
            },
        },
        "8": {"class_type": "PrimitiveInt", "inputs": {"value": seed}},
        "9": {"class_type": "RandomNoise", "inputs": {"noise_seed": ["8", 0]}},
        "10": {
            "class_type": "BasicGuider",
            "inputs": {"model": MODEL_REF, "conditioning": ["7", 0]},
        },
        "11": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
        "12": {
            "class_type": "BasicScheduler",
            "inputs": {
                "model": MODEL_REF,
                "scheduler": "simple",
                "steps": STEPS_REF,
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
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["3", 0]}},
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
                "filename_prefix": "video/BenchTurbo",
                "format": "auto",
                "codec": "auto",
            },
        },
    }


MODEL_REF = ["5", 0]
STEPS_REF = 4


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


def history_span(prompt_id):
    data = http_json("GET", f"/history/{prompt_id}", timeout=60)
    if not data:
        return None, None
    info = data.get(prompt_id) or data[list(data.keys())[0]]
    messages = info.get("status", {}).get("messages", [])
    stamps, cached = [], 0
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


def wait_for(prompt_id, deadline_s=2400):
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        try:
            if http_json("GET", f"/history/{prompt_id}", timeout=30):
                return True
        except Exception:
            pass
        time.sleep(5)
    return False


def build_variant(variant, unet, clip, frames, width, height, seed):
    graph = base_graph(unet, clip, frames, width, height, seed)
    if variant == "plain30":
        # No LoRA node at all: the guider and the scheduler see the raw
        # sigma-shifted model, exactly like turbo_mode="off" in the proxy.
        graph["10"]["inputs"]["model"] = ["5", 0]
        graph["12"]["inputs"]["model"] = ["5", 0]
        graph["12"]["inputs"]["steps"] = 30
    elif variant == "turbo4":
        graph["6"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["5", 0], "lora_name": TURBO_LORA, "strength_model": 1.0},
        }
        graph["10"]["inputs"]["model"] = ["6", 0]
        graph["12"]["inputs"]["model"] = ["6", 0]
        graph["12"]["inputs"]["steps"] = 4
    elif variant == "turbo8":
        graph["6"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["5", 0], "lora_name": TURBO_LORA_8, "strength_model": 1.0},
        }
        graph["10"]["inputs"]["model"] = ["6", 0]
        graph["12"]["inputs"]["model"] = ["6", 0]
        graph["12"]["inputs"]["steps"] = 8
    else:
        raise ValueError(variant)
    return graph


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=141)
    ap.add_argument("--width", type=int, default=1344)
    ap.add_argument("--height", type=int, default=768)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--variants", default="turbo4,plain30")
    ap.add_argument(
        "--unet", default="minimax_h3_fl2va_pruned_fp8_scaled.safetensors"
    )
    ap.add_argument("--clip", default="qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors")
    ap.add_argument("--out", default="/tmp/h3-turbo-vs-plain.json")
    args = ap.parse_args()

    summary = {}
    for variant in [v.strip() for v in args.variants.split(",") if v.strip()]:
        durations = []
        for run in range(args.runs):
            seed = random.randint(1, 2**31 - 1)
            graph = build_variant(
                variant, args.unet, args.clip, args.frames, args.width, args.height, seed
            )
            print(f"[{variant}] run {run} seed={seed}", flush=True)
            resp = http_json(
                "POST",
                "/prompt",
                {"prompt": graph, "client_id": f"bench-turbo-{int(time.time())}-{run}"},
                timeout=60,
            )
            prompt_id = resp["prompt_id"]
            if not wait_for(prompt_id):
                print(f"[{variant}] run {run} TIMEOUT", flush=True)
                continue
            duration, cached = history_span(prompt_id)
            print(f"[{variant}] run {run} {prompt_id} duration={duration}s cached={cached}", flush=True)
            durations.append(duration)
        summary[variant] = {
            "durations": durations,
            "median_s": statistics.median(durations) if durations else None,
        }
        print(f"[{variant}] median={summary[variant]['median_s']}", flush=True)

    with open(args.out, "w") as fh:
        json.dump({"frames": args.frames, "summary": summary}, fh, indent=2)
    print("SUMMARY " + json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
