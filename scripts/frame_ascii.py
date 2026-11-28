"""Render a frame as coarse ANSI-free text art so the layout can be inspected.

Each cell prints a letter for the dominant hue family of that patch:
  r=red  o=orange  y=yellow  g=green  c=cyan  b=blue  m=magenta
  k=black  d=dark grey  w=white/light grey

Usage:
    python frame_ascii.py frame.jpg [cols] [rows]
    python frame_ascii.py frame.jpg --mask mask.png    # 'X' marks masked cells
"""
import sys

import cv2
import numpy as np


def classify(px):
    """px = BGR tuple -> letter."""
    b, g, r = float(px[0]), float(px[1]), float(px[2])
    mx, mn = max(b, g, r), min(b, g, r)
    v = mx
    s = (mx - mn) / max(mx, 1)
    if v < 40:
        return "k"
    if s < 0.18:
        return "w" if v > 165 else ("d" if v > 80 else "k")
    # hue in degrees
    if r >= g and r >= b:
        h = 60 * (((g - b) / max(mx - mn, 1)) % 6)
    elif g >= r and g >= b:
        h = 60 * (((b - r) / max(mx - mn, 1)) + 2)
    else:
        h = 60 * (((r - g) / max(mx - mn, 1)) + 4)
    if h < 15 or h >= 345:
        return "r"
    if h < 40:
        return "o"
    if h < 70:
        return "y"
    if h < 170:
        return "g"
    if h < 200:
        return "c"
    if h < 260:
        return "b"
    return "m"


def render(path, cols=100, mask_path=None):
    img = cv2.imread(path)
    if img is None:
        print("cannot read", path)
        return
    h, w = img.shape[:2]
    rows = max(1, int(cols * h / w / 2.1))
    small = cv2.resize(img, (cols, rows), interpolation=cv2.INTER_AREA)
    mask = None
    if mask_path:
        m = cv2.imread(mask_path, 0)
        if m is not None:
            mask = cv2.resize(m, (cols, rows), interpolation=cv2.INTER_NEAREST)
    print("%s  %dx%d" % (path, w, h))
    print("+" + "-" * cols + "+")
    for y in range(rows):
        line = []
        for x in range(cols):
            if mask is not None and mask[y, x] > 127:
                line.append("X")
            else:
                line.append(classify(small[y, x]))
        print("|" + "".join(line) + "|")
    print("+" + "-" * cols + "+")
    if mask is not None:
        print("X = masked (regenerated) region")


if __name__ == "__main__":
    args = sys.argv[1:]
    mp = None
    if "--mask" in args:
        i = args.index("--mask")
        mp = args[i + 1]
        args = args[:i] + args[i + 2:]
    cols = int(args[1]) if len(args) > 1 else 100
    rows = int(args[2]) if len(args) > 2 else 0
    render(args[0], cols, mp)
