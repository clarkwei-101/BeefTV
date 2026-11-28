"""Compare the detail retained by renders at different resolutions.

Measures edge energy (gradient magnitude) in the masked region and in the
preserved background, relative to the source frame. A render that is too
soft shows markedly less edge energy than the source.

Usage:
    python detail_compare.py --videos out1=DIR/a.mp4,out2=DIR/b.mp4 \
        --frames DIR --masks DIR
"""
import argparse
import os
import subprocess
import tempfile

import cv2
import numpy as np


def edge_energy(img, m=None):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, 3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, 3)
    e = np.sqrt(gx * gx + gy * gy)
    if m is None:
        return float(e.mean())
    return float(e[m].mean()) if m.any() else -1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--videos", required=True,
                    help="comma separated label=path")
    ap.add_argument("--frames", required=True)
    ap.add_argument("--masks", required=True)
    args = ap.parse_args()

    frames = sorted(f for f in os.listdir(args.frames) if f.endswith(".jpg"))

    def src_stats():
        rows = []
        for i in range(0, len(frames), 8):
            s = cv2.imread(os.path.join(args.frames, frames[i]))
            m = cv2.imread(os.path.join(args.masks,
                                       os.path.splitext(frames[i])[0] + ".png"), 0)
            if s is None or m is None:
                continue
            mb = m > 127
            rows.append((edge_energy(s), edge_energy(s, mb),
                         edge_energy(s, ~mb)))
        return np.array(rows)

    src = src_stats()
    print("SOURCE        edge=%.1f  edge_in_mask=%.1f  edge_bg=%.1f" % (
        src[:, 0].mean(), src[:, 1].mean(), src[:, 2].mean()))

    for entry in args.videos.split(","):
        label, path = entry.split("=", 1)
        if not os.path.exists(path):
            print("%-12s MISSING %s" % (label, path))
            continue
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", path,
                            "-fps_mode", "passthrough", os.path.join(td, "o_%05d.png")],
                           check=True)
            outs = sorted(os.listdir(td))
            rows = []
            for i in range(0, len(outs), 8):
                o = cv2.imread(os.path.join(td, outs[i]))
                if o is None:
                    continue
                name = "%05d" % i
                s = cv2.imread(os.path.join(args.frames, name + ".jpg"))
                m = cv2.imread(os.path.join(args.masks, name + ".png"), 0)
                if s is None or m is None:
                    continue
                s = cv2.resize(s, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_AREA)
                m = cv2.resize(m, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_NEAREST)
                mb = m > 127
                rows.append((edge_energy(o), edge_energy(o, mb),
                             edge_energy(o, ~mb)))
        if not rows:
            print("%-12s no frames" % label)
            continue
        r = np.array(rows)
        print("%-12s edge=%.1f  edge_in_mask=%.1f  edge_bg=%.1f   "
              "(bg ratio vs src=%.2f)" % (
                  label, r[:, 0].mean(), r[:, 1].mean(), r[:, 2].mean(),
                  r[:, 2].mean() / src[:, 2].mean()))


if __name__ == "__main__":
    main()
