"""Compare a VACE output against its source frame at matched resolution.

Reports diff inside and outside the mask region, and how much colour drift
happens in the "kept" background (which must stay near zero for the set to be
preserved).
"""
import sys

import cv2
import numpy as np


def main():
    src_path, out_path, mask_path = sys.argv[1:4]
    src = cv2.imread(src_path)
    out = cv2.imread(out_path)
    mask = cv2.imread(mask_path, 0)
    if out.shape != src.shape:
        out = cv2.resize(out, (src.shape[1], src.shape[0]), interpolation=cv2.INTER_AREA)
    if mask.shape != src.shape[:2]:
        mask = cv2.resize(mask, (src.shape[1], src.shape[0]), interpolation=cv2.INTER_NEAREST)
    m = (mask > 127).astype(np.float32)
    d = np.abs(src.astype(np.float32) - out.astype(np.float32)).mean(axis=2)
    inside = d[m > 0.5]
    outside = d[m <= 0.5]
    print("frame %s" % src_path)
    print("  mask frac      %.3f" % m.mean())
    print("  inside  diff   %.1f" % (inside.mean() if inside.size else -1))
    print("  outside diff   %.1f" % (outside.mean() if outside.size else -1))
    gray_s = cv2.cvtColor(src, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gray_o = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gs = cv2.Sobel(gray_s, cv2.CV_32F, 1, 0, 3)
    go = cv2.Sobel(gray_o, cv2.CV_32F, 1, 0, 3)
    print("  gradient diff  %.1f (whole frame)" % np.abs(gs - go).mean())


if __name__ == "__main__":
    main()
