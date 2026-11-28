"""Assemble the final character-replacement video.

Joins the per-shot VACE renders (s00.mp4 ... s25.mp4) in shot order and muxes
the original video's audio track back in.

Frame accounting matters here: VACE renders each shot in 4n+1 windows and the
overlap frame between windows is trimmed, so a rendered shot can be a few
frames shorter than the source shot. The assembled video must still be exactly
as long as the source, otherwise the audio drifts against the picture. Each
shot is therefore padded back to its source length by holding its last frame
(a freeze of at most 3 frames at a cut is imperceptible), and any surplus is
dropped.

Usage:
    python assemble_final.py --shots-dir /tmp/vace_out \
        --original /path/to/source.mp4 --out ~/Desktop/人物替换_红发女与红肥鸟.mp4
"""
import argparse
import json
import os
import subprocess
import sys

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")


def run(cmd):
    print("+ %s" % " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def frame_count(path):
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "v:0", "-count_frames",
         "-show_entries", "stream=nb_read_frames",
         "-of", "csv=p=0", path],
        capture_output=True, text=True, check=True).stdout.strip()
    return int(out.split(",")[0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots-dir", required=True)
    ap.add_argument("--original", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--shots-json", default="/tmp/shots.json")
    ap.add_argument("--fps", type=int, default=30)
    args = ap.parse_args()

    with open(args.shots_json) as fh:
        shots = json.load(fh)

    src_fps = 30
    src_frames = int(subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "v:0", "-count_frames",
         "-show_entries", "stream=nb_read_frames",
         "-of", "csv=p=0", args.original],
        capture_output=True, text=True, check=True).stdout.strip().split(",")[0])

    # shot id -> source frame count
    src_counts = {}
    for shot in shots:
        lo = int(round(shot["start"] * src_fps))
        hi = int(round(shot["end"] * src_fps))
        src_counts[shot["id"]] = hi - lo + 1

    padded_dir = os.path.join(args.shots_dir, "_padded")
    os.makedirs(padded_dir, exist_ok=True)

    parts = []
    missing = []
    for shot in shots:
        sid = shot["id"]
        path = os.path.join(args.shots_dir, "s%02d.mp4" % sid)
        if not os.path.exists(path):
            missing.append(sid)
            continue
        want = src_counts[sid]
        have = frame_count(path)
        dst = os.path.join(padded_dir, "s%02d.mp4" % sid)
        if have == want:
            os.replace(path, dst)
        elif have < want:
            # hold the last frame for the missing tail
            run([FFMPEG, "-y", "-v", "error",
                 "-i", path,
                 "-vf", "tpad=stop_mode=clone:stop_duration=%.4f"
                        % ((want - have) / float(src_fps)),
                 "-frames:v", str(want), "-r", str(src_fps),
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
                 "-pix_fmt", "yuv420p", dst])
        else:
            run([FFMPEG, "-y", "-v", "error",
                 "-i", path, "-frames:v", str(want), "-r", str(src_fps),
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
                 "-pix_fmt", "yuv420p", dst])
        parts.append(dst)
        print("s%02d: have=%d want=%d -> %s" % (sid, have, want, os.path.basename(dst)),
              flush=True)

    if missing:
        print("MISSING shots: %s" % missing, file=sys.stderr)
        sys.exit(1)

    list_path = os.path.join(args.shots_dir, "concat.txt")
    with open(list_path, "w") as fh:
        for p in parts:
            fh.write("file '%s'\n" % os.path.abspath(p))

    silent = os.path.join(args.shots_dir, "_joined.mp4")
    run([FFMPEG, "-y", "-v", "error", "-f", "concat", "-safe", "0",
         "-i", list_path, "-c", "copy", silent])

    run([FFMPEG, "-y", "-v", "error",
         "-i", silent,
         "-i", args.original,
         "-map", "0:v:0", "-map", "1:a:0?",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
         "-shortest", "-movflags", "+faststart",
         args.out])

    print("source frames: %d" % src_frames, flush=True)
    probe = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries",
         "stream=codec_type,width,height,r_frame_rate,nb_read_frames,duration",
         "-count_frames", "-of", "default=nw=1", args.out],
        capture_output=True, text=True, check=True)
    print(probe.stdout)


if __name__ == "__main__":
    main()
