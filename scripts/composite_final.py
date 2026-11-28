"""Composite the VACE render over the original video, inside the mask only.

VACE regenerates the whole frame, so even the "preserved" background drifts
from the source (measured 13-46 mean abs diff on the far background). The
user's requirement is to replace the two characters and leave the set
untouched, so the deliverable is built by taking the original pixels
everywhere outside the character mask and the VACE pixels only inside it.

The mask is feathered (dilate + gaussian blur) so the regenerated character
blends into the original plate instead of showing a hard cut line.

Usage:
    python composite_final.py --src source.mp4 --render render.mp4 \
        --masks /tmp/vacemasks2/mask --out final.mp4
"""
import argparse
import os
import subprocess
import sys


def run(cmd):
    print("+ %s" % " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--render", required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--frames", type=int, default=1848)
    ap.add_argument("--dilate", type=int, default=9)
    ap.add_argument("--blur", type=float, default=6.0)
    args = ap.parse_args()

    work = "/tmp/_composite_work"
    os.makedirs(work, exist_ok=True)
    src_dir = os.path.join(work, "src")
    ren_dir = os.path.join(work, "ren")
    msk_dir = os.path.join(work, "msk")
    for d in (src_dir, ren_dir, msk_dir):
        os.makedirs(d, exist_ok=True)

    # 1. decode source and render to identical-size PNG sequences
    for src, out in ((args.src, src_dir), (args.render, ren_dir)):
        run(["ffmpeg", "-y", "-v", "error", "-i", src,
             "-fps_mode", "passthrough", "-start_number", "0",
             os.path.join(out, "%05d.png")])

    # 2. build a feathered alpha matte per frame from the mask sequence
    import cv2
    import numpy as np

    mask_files = sorted(f for f in os.listdir(args.masks) if f.endswith(".png"))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (args.dilate, args.dilate))
    for idx, mf in enumerate(mask_files):
        m = cv2.imread(os.path.join(args.masks, mf), 0)
        if m is None:
            continue
        binary = (m > 127).astype(np.uint8) * 255
        grown = cv2.dilate(binary, kernel, iterations=1)
        soft = cv2.GaussianBlur(grown.astype(np.float32), (0, 0),
                                sigmaX=args.blur, sigmaY=args.blur)
        alpha = np.clip(soft / 255.0, 0.0, 1.0)
        cv2.imwrite(os.path.join(msk_dir, "%05d.png" % idx),
                    (alpha * 255).astype(np.uint8))

    # 3. composite frame by frame
    out_dir = os.path.join(work, "out")
    os.makedirs(out_dir, exist_ok=True)
    n = min(len(os.listdir(src_dir)), len(os.listdir(ren_dir)), args.frames)
    for i in range(n):
        s = cv2.imread(os.path.join(src_dir, "%05d.png" % i))
        r = cv2.imread(os.path.join(ren_dir, "%05d.png" % i))
        a = cv2.imread(os.path.join(msk_dir, "%05d.png" % i), 0)
        if s is None or r is None or a is None:
            continue
        if r.shape != s.shape:
            r = cv2.resize(r, (s.shape[1], s.shape[0]), interpolation=cv2.INTER_AREA)
        alpha = (a.astype(np.float32) / 255.0)[:, :, None]
        comp = s.astype(np.float32) * (1.0 - alpha) + r.astype(np.float32) * alpha
        cv2.imwrite(os.path.join(out_dir, "%05d.png" % i),
                    np.clip(comp, 0, 255).astype(np.uint8))
    print("composited %d frames" % n, flush=True)

    # 4. encode with the original audio
    run(["ffmpeg", "-y", "-v", "error",
         "-framerate", str(args.fps), "-i", os.path.join(out_dir, "%05d.png"),
         "-i", args.src,
         "-map", "0:v:0", "-map", "1:a:0?",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
         "-pix_fmt", "yuv420p", "-r", str(args.fps),
         "-c:a", "aac", "-b:a", "192k",
         "-shortest", "-movflags", "+faststart",
         args.out])

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-show_entries",
         "stream=codec_type,width,height,r_frame_rate,nb_read_frames,duration",
         "-of", "default=nw=1", args.out],
        capture_output=True, text=True, check=True)
    print(probe.stdout)


if __name__ == "__main__":
    main()
