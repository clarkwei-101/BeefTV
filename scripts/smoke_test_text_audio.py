#!/usr/bin/env python3
"""Smoke-test the text and audio models the proxy exposes.

Images and video are covered by ``smoke_test_local_models.py``; this covers
the other two surfaces. Text goes through ``/v1/chat/completions`` (the
proxy's Ollama leg) and audio through ``/v1/audio/speech``.

Both surfaces have a failure mode that a status code alone does not catch:
the Ollama leg can answer 200 with an empty body when the model's thinking
block is not disabled, and the Piper leg can return a WAV file that contains
silence. Both are checked here.
"""
import argparse
import json
import os
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave

PROXY = os.environ.get("CLARKWEITV_PROXY_URL", "http://127.0.0.1:8198")
TOKEN = ""
for path in ("/tmp/proxy_token.txt",):
    if os.path.exists(path):
        TOKEN = open(path).read().strip()
        break

TEXT_MODELS = [
    "qwen3",
    "qwen2.5vl",
    "qwen2.5vl-3b",
    "emotional-qwen3",
    "emotional-qwen3-v3",
    "emotional-qwen3-enhanced",
    "emotional-companion",
    "furina",
]
AUDIO_MODELS = ["piper", "piper-chaowen", "piper-xiaoya"]


def call(path, payload=None, method="GET", timeout=300, raw=False):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        PROXY + path,
        data=data,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            if raw:
                return resp.status, body
            return resp.status, json.loads(body or b"{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        if raw:
            return exc.code, body.encode()
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"raw": body[:300]}


def test_text(model):
    started = time.time()
    status, body = call(
        "/v1/chat/completions",
        {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with the single word: ready"}],
            "stream": False,
        },
        "POST",
        timeout=420,
    )
    if status != 200:
        return False, f"http {status}: {json.dumps(body)[:180]}", time.time() - started
    choices = body.get("choices") or []
    content = ""
    if choices:
        content = (choices[0].get("message") or {}).get("content") or ""
    if not content.strip():
        return False, "empty content (thinking block not disabled?)", time.time() - started
    return True, f"{content.strip()[:60]!r}", time.time() - started


def test_audio(model):
    started = time.time()
    status, blob = call(
        "/v1/audio/speech",
        {"model": model, "input": "Hello from the clarkweiTV local speech test.",
         "voice": "huayan", "response_format": "wav"},
        "POST",
        timeout=180,
        raw=True,
    )
    if status != 200:
        return False, f"http {status}: {str(blob)[:180]}", time.time() - started
    path = "/tmp/smoke-speech.wav"
    with open(path, "wb") as fh:
        fh.write(blob)
    try:
        with wave.open(path, "rb") as wav:
            frames = wav.getnframes()
            rate = wav.getframerate()
            duration = frames / rate if rate else 0
            raw = wav.readframes(frames)
    except wave.Error as exc:
        return False, f"not a valid wav: {exc}", time.time() - started
    if duration < 0.3:
        return False, f"too short: {duration:.2f}s", time.time() - started
    # A WAV that decodes to silence means Piper ran but produced no speech.
    peak = 0
    for i in range(0, len(raw), 2):
        value = abs(raw[i] | (raw[i + 1] << 8 if i + 1 < len(raw) else 0))
        peak = max(peak, value)
    if peak < 100:
        return False, f"silent output (peak={peak})", time.time() - started
    return True, f"{duration:.2f}s peak={peak}", time.time() - started


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="text", choices=["text", "audio", "both"])
    args = ap.parse_args()

    status, body = call("/v1/models")
    if status != 200:
        print(f"cannot read catalog: {status}")
        return 1
    available = {m["id"] for m in body["data"]}

    results = []
    if args.only in ("text", "both"):
        for model in TEXT_MODELS:
            if model not in available:
                continue
            ok, detail, elapsed = test_text(model)
            results.append((model, ok, detail, elapsed))
            print(f"{'PASS' if ok else 'FAIL'} {model:24s} {elapsed:7.1f}s  {detail}", flush=True)
    if args.only in ("audio", "both"):
        for model in AUDIO_MODELS:
            if model not in available:
                continue
            ok, detail, elapsed = test_audio(model)
            results.append((model, ok, detail, elapsed))
            print(f"{'PASS' if ok else 'FAIL'} {model:24s} {elapsed:7.1f}s  {detail}", flush=True)

    print()
    passed = sum(1 for _, ok, _, _ in results if ok)
    print(f"RESULT: {passed}/{len(results)} passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
