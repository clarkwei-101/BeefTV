"""Drive one VACE worker: render its assigned shots sequentially.

Each worker targets a dedicated ComfyUI instance (port) and uses its own
staging directory name so parallel workers never race on input files.

Usage:
    COMFY_URL=http://127.0.0.1:8188 python vace_driver.py \
        --shots 1,3,5,7,15,21,22,25 --stage w0
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.environ.get("VACE_PY", sys.executable)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", required=True)
    ap.add_argument("--stage", required=True)
    ap.add_argument("--masks", default="/tmp/vacemasks2")
    ap.add_argument("--shots-json", default=os.path.expanduser("~/shots.json"))
    ap.add_argument("--out", default="/tmp/vace_out")
    ap.add_argument("--refs",
                    default="/home/clarkwei/ComfyUI/input/clarkwei/refs/girl_threeview.jpg,"
                            "/home/clarkwei/ComfyUI/input/clarkwei/refs/bird_threeview.jpg")
    ap.add_argument("--prompts", default="/tmp/vace_prompts.json")
    ap.add_argument("--steps", type=int, default=15)
    ap.add_argument("--max-frames", type=int, default=49)
    args = ap.parse_args()

    # DGX has no ffmpeg on the default PATH; the conda env has a static build.
    ffmpeg_dir = "/home/clarkwei/miniconda3/envs/longcat/bin"
    os.environ["PATH"] = ffmpeg_dir + ":" + os.environ.get("PATH", "")

    for shot in [s for s in args.shots.split(",") if s.strip()]:
        cmd = [PY, os.path.join(HERE, "vace_worker.py"),
               "--shot", shot,
               "--masks", args.masks,
               "--shots", args.shots_json,
               "--out", args.out,
               "--refs", args.refs,
               "--prompts", args.prompts,
               "--width", "1280", "--height", "640",
               "--steps", str(args.steps),
               "--max-frames", str(args.max_frames),
               "--stage", args.stage]
        t0 = time.time()
        print("=== worker %s shot %s ===" % (args.stage, shot), flush=True)
        proc = subprocess.run(cmd, env=os.environ.copy())
        print("=== worker %s shot %s exit=%d in %.0fs ==="
              % (args.stage, shot, proc.returncode, time.time() - t0), flush=True)
        if proc.returncode != 0:
            print("WORKER_FAIL %s %s" % (args.stage, shot), flush=True)
            continue
        # the shot file is the contract: a chunk-joined sNN.mp4 must exist
        out_path = os.path.join(args.out, "s%02d.mp4" % int(shot))
        if not os.path.exists(out_path):
            print("WORKER_MISSING %s %s" % (args.stage, shot), flush=True)
    print("WORKER_DONE %s" % args.stage, flush=True)


if __name__ == "__main__":
    main()
