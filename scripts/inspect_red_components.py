"""Inspect the saturated-red components of sample frames.

Prints, per component: area, bbox, mean BGR, mean V, and whether it hugs the
frame border. Used to design a tighter character mask -- the current masks
occasionally swallow the red-lit wall (one component covering 50% of frame),
which would destroy the set instead of just replacing the characters.
"""
import os
import sys

import cv2
import numpy as np


def saturated_red(frame_bgr, vmin=70, ratio=1.30):
    b, g, r = [frame_bgr[:, :, i].astype(np.int16) for i in range(3)]
    mx = np.maximum(np.maximum(b, g), r)
    mn = np.minimum(np.minimum(b, g), b)
    sat = (mx - mn) / np.maximum(mx, 1)
    m = ((r > vmin) & (r > b * ratio) & (r > g * 1.12) & (sat > 0.45)).astype(np.uint8)
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))


def main():
    frame_dir = sys.argv[1]
    files = sorted(os.listdir(frame_dir))
    idxs = [int(x) for x in sys.argv[2].split(",")] if len(sys.argv) > 2 else \
        list(range(0, len(files), 240))
    h = w = 0
    for idx in idxs:
        fp = os.path.join(frame_dir, files[idx])
        frame = cv2.imread(fp)
        if frame is None:
            continue
        h, w = frame.shape[:2]
        rm = saturated_red(frame)
        n, lab, stats, _ = cv2.connectedComponentsWithStats(rm, 8)
        comps = []
        for j in range(1, n):
            area = int(stats[j][4])
            if area < 2000:
                continue
            x, y, cw, ch = stats[j][:4]
            comp = (lab == j)
            mean = frame[comp].mean(axis=0)
            v = float(frame[comp][:, 2].mean())
            touches = sum([y <= 2, y + ch >= h - 3, x <= 2, x + cw >= w - 3])
            comps.append((area, (int(x), int(y), int(x + cw), int(y + ch)),
                          tuple(int(v) for v in mean), int(v), touches))
        comps.sort(key=lambda t: -t[0])
        print("frame %d (%dx%d) redpix=%.3f" % (
            idx, w, h, rm.mean()), flush=True)
        for a, b, mean, v, t in comps[:6]:
            print("    area=%7d frac=%.3f bbox=%s meanBGR=%s meanV=%3d borders=%d"
                  % (a, a / float(w * h), b, mean, v, t), flush=True)


if __name__ == "__main__":
    main()
