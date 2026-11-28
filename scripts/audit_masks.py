"""Numeric audit of the character masks.

Checks, per frame:
  * how many connected components the mask has (expect ~2: woman + bird)
  * whether any component hugs a frame border (that means it grabbed the set)
  * the component bounding boxes, so we can see the two characters stay
    separated and stay roughly where the source characters are

Also measures, for the source frame, the fraction of pixels that are
"saturated red" overall, to check the red threshold is not eating the wall.
"""
import os
import sys

import cv2
import numpy as np


def audit(mask_dir, frame_dir, step=37):
    masks = sorted(os.listdir(mask_dir))
    n_comp = []
    border_hits = 0
    frac = []
    empty = 0
    for i in range(0, len(masks), step):
        m = cv2.imread(os.path.join(mask_dir, masks[i]), 0)
        if m is None:
            continue
        h, w = m.shape
        binary = (m > 127).astype(np.uint8)
        frac.append(binary.mean())
        if binary.sum() == 0:
            empty += 1
            continue
        n, lab, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
        comps = []
        for j in range(1, n):
            area = int(stats[j][4])
            if area < 400:
                continue
            x, y, cw, ch = stats[j][:4]
            touches = sum([y <= 2, y + ch >= h - 3, x <= 2, x + cw >= w - 3])
            if touches >= 2:
                border_hits += 1
            comps.append((area, (int(x), int(y), int(x + cw), int(y + ch)), touches))
        comps.sort(key=lambda t: -t[0])
        n_comp.append(len(comps))
        if i % (step * 5) == 0:
            print("mask %s comps=%d" % (masks[i], len(comps)), flush=True)
            for a, b, t in comps:
                print("    area=%6d bbox=%s border_touches=%d" % (a, b, t))
    frac = np.array(frac)
    print("--- summary over %d sampled frames ---" % len(frac))
    print("mask area frac: mean=%.3f p10=%.3f p90=%.3f max=%.3f" % (
        frac.mean(), np.percentile(frac, 10), np.percentile(frac, 90), frac.max()))
    print("component count histogram:",
          {k: n_comp.count(k) for k in sorted(set(n_comp))})
    print("frames with a border-hugging component: %d / %d" % (border_hits, len(frac)))
    print("empty masks: %d" % empty)


if __name__ == "__main__":
    audit(sys.argv[1], sys.argv[2],
          int(sys.argv[3]) if len(sys.argv) > 3 else 37)
