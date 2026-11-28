"""Compare a VACE output video against its source frames at matched indices.

For each sampled frame index N:
  * source frame N (full res) downscaled to the render resolution
  * output frame N (render resolution)
  * mask frame N

Reports mean abs diff inside vs outside the mask region, and a temporal
baseline (frame N vs frame N+1) so we can tell a real inpaint from a copy.
"""
import os
import subprocess
import sys
import tempfile

import cv2
import numpy as np


def main():
    src_video, out_video, mask_dir, frame_dir, step = sys.argv[1:6]
    step = int(step)

    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", out_video,
                        "-fps_mode", "passthrough", os.path.join(td, "o_%05d.png")],
                       check=True)
        outs = sorted(os.listdir(td))

        for i in range(0, len(outs), step):
            o = cv2.imread(os.path.join(td, outs[i]))
            if o is None:
                continue
            name = "%05d" % i
            s = cv2.imread(os.path.join(frame_dir, name + ".jpg"))
            m = cv2.imread(os.path.join(mask_dir, name + ".png"), 0)
            if s is None or m is None:
                continue
            s = cv2.resize(s, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_AREA)
            m = cv2.resize(m, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_NEAREST)
            mf = (m > 127).astype(np.float32)
            d = np.abs(s.astype(np.float32) - o.astype(np.float32)).mean(axis=2)
            inside = d[mf > 0.5]
            outside = d[mf <= 0.5]
            tmp = 0.0
            nxt = cv2.imread(os.path.join(frame_dir, "%05d.jpg" % (i + 1)))
            if nxt is not None:
                nxt = cv2.resize(nxt, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_AREA)
                tmp = np.abs(s.astype(np.float32) - nxt.astype(np.float32)).mean()
            print("frame %s  in=%6.1f  out=%6.1f  temporal=%5.1f  maskfrac=%.3f" % (
                name, inside.mean() if inside.size else -1,
                outside.mean() if outside.size else -1, tmp, mf.mean()))


if __name__ == "__main__":
    main()
