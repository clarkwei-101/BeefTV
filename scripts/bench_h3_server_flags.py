#!/usr/bin/env python3
"""Benchmark the *production* H3 graph on the DGX across ComfyUI server flags.

Why this exists separately from ``bench_h3_variants.py`` / ``bench_h3_attention_ab.py``:

  * Those two benchmark the **int8 ConvRot** checkpoint at **124 frames**.
    The shipped graph runs the **fp8_scaled** checkpoint at the frame count the
    product actually asks for, so their numbers do not describe the product.
  * ComfyUI bakes its attention backend in from argv, so a flag comparison
    is only honest if the server is restarted per variant. That is done here.

Measurement rules (kept identical to the sibling scripts so the numbers are
comparable with the ones already recorded):

  * the timing window comes from ComfyUI's own ``history`` timestamps, never
    from a client poll loop;
  * every variant gets a warmup render first, so the ~20 GB weight load is
    excluded;
  * the measured render uses a **different seed**, because reusing the warmup
    seed lets ComfyUI serve the whole graph from its execution cache and
    report 0.0s -- which would compare as an infinite speedup;
  * a variant whose render fails is recorded as FAILED and never folded into
    the speedup table.

Usage:
    python3 scripts/bench_h3_server_flags.py --variants sage,sage_fast
"""
import argparse
import json
import pathlib
import re
import subprocess
import time
import urllib.request

HERE = pathlib.Path(__file__).parent
COMFY = "http://192.168.1.193:8188"
RESTART = "/home/clarkwei/restart_comfy.sh"

# The graph the proxy actually ships for the "fast" profile: fp8 DiT, the
# nvfp4 text encoder, the 4-step 768p turbo LoRA, 4 sampler steps.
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
            "filename_prefix": "video/BenchH3",
            "format": "auto",
            "codec": "auto",
        },
    },
}

BASE_ARGS = [
    "--listen", "0.0.0.0",
    "--port", "8188",
    "--bf16-vae",
    "--preview-method", "auto",
    "--reserve-vram", "4",
]

VARIANTS = {
    # Plain PyTorch SDPA attention (what the DGX was actually running before
    # the cron line was fixed -- the systemd unit had sage, the cron did not,
    # and the cron won the boot race).
    "pytorch": BASE_ARGS,
    "sage": BASE_ARGS + ["--use-sage-attention"],
    # ComfyUI's untested-but-official fast paths. fp8_matrix_mult lets the
    # fp8_scaled DiT use fp8 tensor cores for its matmuls.
    "sage_fp8mm": BASE_ARGS + ["--use-sage-attention", "--fast", "fp8_matrix_mult"],
    "sage_cublas": BASE_ARGS + ["--use-sage-attention", "--fast", "cublas_ops"],
    "sage_all": BASE_ARGS + ["--use-sage-attention", "--fast"],
}


def ssh(cmd, timeout=120):
    return subprocess.run(
        ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "dgx", cmd],
        capture_output=True, text=True, timeout=timeout)


def wait_comfy(deadline_s=300):
    t0 = time.time()
    while time.time() - t0 < deadline_s:
        try:
            with urllib.request.urlopen(f"{COMFY}/queue", timeout=8) as r:
                json.load(r)
            return True
        except Exception:
            time.sleep(3)
    return False


def queue_empty(timeout_s=30):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{COMFY}/queue", timeout=15) as r:
                q = json.load(r)
            if not q.get("queue_running") and not q.get("queue_pending"):
                return True
        except Exception:
            pass
        time.sleep(3)
    return False


def active_backend():
    """Which attention backend the *current* server actually loaded.

    Reads the log tail after the restart, because the log is appended to
    across runs and an older startup line would otherwise answer.
    """
    out = ssh("tail -80 /home/clarkwei/.local/share/comfyui-dgx.log "
              "| grep -iE 'Using (sage|pytorch|flash|split|sub quadratic)' | tail -1",
              timeout=30).stdout.strip()
    return re.sub(r"\x1b\[[0-9;]*m", "", out)


def build_graph(prompt, seed, length):
    graph = json.loads(json.dumps(PROD_GRAPH))
    graph["7"]["inputs"]["prompt"] = prompt
    graph["7"]["inputs"]["length"] = length
    graph["8"]["inputs"]["value"] = seed
    return graph


def post(graph):
    body = json.dumps({"prompt": graph, "client_id": "h3-flags"}).encode()
    req = urllib.request.Request(COMFY + "/prompt", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["prompt_id"]


def run_one(graph, tag):
    pid = post(graph)
    deadline = time.time() + 3600
    while time.time() < deadline:
        time.sleep(8)
        try:
            with urllib.request.urlopen(f"{COMFY}/history/{pid}", timeout=20) as r:
                h = json.load(r)
        except Exception:
            continue
        if pid not in h:
            continue
        e = h[pid]
        msgs = e["status"]["messages"]
        ts = [m[1]["timestamp"] for m in msgs
              if isinstance(m[1], dict) and m[1].get("timestamp")]
        dur = (max(ts) - min(ts)) / 1000 if len(ts) >= 2 else 0.0
        cached = any(m[0] == "execution_cached" for m in msgs)
        outputs = {}
        for node_out in e.get("outputs", {}).values():
            for img in node_out.get("images", []):
                outputs[img.get("filename")] = img
        return {
            "tag": tag,
            "prompt_id": pid,
            "duration_s": round(dur, 1),
            "status": e["status"]["status_str"],
            "fully_cached": cached,
            "n_messages": len(msgs),
            "outputs": list(outputs.values()),
        }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--variants", default="pytorch,sage")
    ap.add_argument("--prompt",
                    default="a paper boat drifting on a calm lake at sunset, gentle ripples, cinematic")
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--length", type=int, default=56,
                    help="Frame count. 56 == the length the product's 2.3s "
                         "clip request resolves to on the 17k+5 grid.")
    ap.add_argument("--out", default="h3-server-flags.json")
    a = ap.parse_args()

    results = []
    for name in a.variants.split(","):
        if name not in VARIANTS:
            raise SystemExit(f"unknown variant {name}; known: {sorted(VARIANTS)}")
        args = VARIANTS[name]
        print(f"\n=== {name} ===", flush=True)
        print(f"  args: {' '.join(args)}", flush=True)
        r = ssh(f"{RESTART} {' '.join(args)}", timeout=120)
        if r.returncode != 0 or not wait_comfy():
            raise RuntimeError("ComfyUI restart failed")
        print(f"  backend: {active_backend()}", flush=True)

        print("  warmup...", flush=True)
        w = run_one(build_graph(a.prompt, a.seed, a.length), "warmup")
        print(f"  warmup {w['duration_s']}s {w['status']}", flush=True)
        queue_empty()
        time.sleep(10)

        m = run_one(build_graph(a.prompt, a.seed + 1, a.length), "measured")
        if m["status"] != "success":
            print(f"  FAILED: {m['status']}", flush=True)
            results.append({"variant": name, "args": args, "failed": m["status"], **m})
            (HERE / a.out).write_text(json.dumps(results, indent=2))
            continue
        if m["duration_s"] <= 0:
            raise RuntimeError(
                f"{name}: measured render reported {m['duration_s']}s "
                f"(fully_cached={m['fully_cached']}); refusing to record a "
                "meaningless speedup")
        print(f"  measured {m['duration_s']}s {m['status']}", flush=True)
        results.append({"variant": name, "args": args, **m})
        (HERE / a.out).write_text(json.dumps(results, indent=2))

    print("\n=== RESULT ===")
    base = next((r for r in results if not r.get("failed")), None)
    for r in results:
        if r.get("failed"):
            print(f"  {r['variant']:<12} FAILED ({r['failed']}) - not a speedup")
            continue
        sp = (f"  {base['duration_s'] / r['duration_s']:.3f}x"
              if base and base.get("duration_s") else "")
        print(f"  {r['variant']:<12} {r['duration_s']:>7}s{sp}")
    print("DONE")
