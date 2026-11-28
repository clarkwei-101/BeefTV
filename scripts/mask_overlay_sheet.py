"""Build a contact sheet showing source frames with the mask overlaid.

Used to eyeball whether the character masks actually hug the characters
instead of grabbing the red-lit wall.

Usage:
    python mask_overlay_sheet.py --frames DIR --masks DIR --out out.jpg \
        --start 0 --count 12 --step 150
"""
import argparse
import os

import cv2
import numpy as np


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--count", type=int, default=12)
    ap.add_argument("--step", type=int, default=150)
    ap.add_argument("--cell", type=int, default=320)
    args = ap.parse_args()

    files = sorted(os.listdir(args.frames))
    picks = [args.start + i * args.step for i in range(args.count)]
    picks = [p for p in picks if p < len(files)]

    cells = []
    for idx in picks:
        fp = os.path.join(args.frames, files[idx])
        mp = os.path.join(args.masks, os.path.splitext(files[idx])[0] + ".png")
        img = cv2.imread(fp)
        msk = cv2.imread(mp, 0)
        if img is None or msk is None:
            continue
        msk = cv2.resize(msk, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_NEAREST)
        overlay = img.copy()
        tint = np.zeros_like(img)
        tint[:, :, 2] = 255  # BGR: red tint
        m = (msk > 127)[:, :, None]
        overlay = np.where(m, (overlay.astype(np.float32) * 0.45 +
                               tint.astype(np.float32) * 0.55).astype(np.uint8), overlay)
        cv2.putText(overlay, str(idx), (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                    (255, 255, 255), 2, cv2.LINE_AA)
        cells.append(cv2.resize(overlay, (args.cell, args.cell // 2)))

    if not cells:
        print("no cells")
        return
    rows = []
    for i in range(0, len(cells), 4):
        row = cells[i:i + 4]
        while len(row) < 4:
            row.append(np.zeros_like(cells[0]))
        rows.append(np.hstack(row))
    sheet = np.vstack(rows)
    cv2.imwrite(args.out, sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])
    print("wrote", args.out, sheet.shape)


if __name__ == "__main__":
    main()
