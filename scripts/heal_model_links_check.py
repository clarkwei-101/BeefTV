#!/usr/bin/env python3
"""Diagnose local model-link integrity for scripts/heal-model-links.sh.

The model picker is driven by the data-directory snapshot
``local-model-config.json``, not by the database. This module reports every
integrity problem in that snapshot so the shell wrapper can decide whether to
repair it.

Checks performed:

1. Every LOCAL profile carries a ``logicalModelId`` (without it the frontend
   sends nothing and the task is rejected).
2. No retired local channel is still present.
3. The five default selections (image / video / text / audio / assistant)
   resolve to a listed model.
4. The four capability lists are non-empty.
5. No local profile points at a model the proxy no longer serves. The proxy
   ``GET /v1/models`` roster is the authority on what this box can run; a
   stale entry shows up in the picker, gets selected, then fails at
   generation time with an upstream error that says nothing about the real
   cause.

The result is printed to stdout as one JSON object. Nothing is written and
nothing is mutated: repair is the shell wrapper's job.
"""

import json
import sys
import urllib.request

# Channel ids the backend admission map can resolve to a proxy endpoint.
# A local channel outside this set is retired: the backend rejects its model
# ids with 「模型目录已更新，请重新选择」.
ADMISSION_CHANNEL_IDS = {
    "dgx-flux-local",
    "dgx-sdxl-local",
    "minimax-h3-local",
    "dgx-minimax-local",
    "dgx-wan-local",
    "mac-ollama-local",
    "mac-piper-local",
}

CAPABILITY_LISTS = (
    ("imageModels", "imageModel"),
    ("videoModels", "videoModel"),
    ("textModels", "textModel"),
    ("audioModels", "audioModel"),
)


def _read_live_config(backend):
    """Read the effective config from the running backend, or None."""
    try:
        url = backend.rstrip("/") + "/api/workspace/model-config"
        with urllib.request.urlopen(url, timeout=8) as response:
            envelope = json.loads(response.read() or b"{}")
    except Exception:
        return None
    data = envelope.get("data") if isinstance(envelope, dict) else None
    if not isinstance(data, dict):
        return None
    config = data.get("config")
    return config if isinstance(config, dict) else None


def _read_file_config(path):
    """Read the config from the snapshot file, or None."""
    try:
        with open(path) as handle:
            document = json.load(handle)
    except Exception as exc:
        return None, "snapshot unreadable: %s" % exc
    if not isinstance(document, dict):
        return None, "snapshot has no config object"
    config = document.get("config")
    if not isinstance(config, dict):
        return None, "snapshot has no config object"
    return config, None


def _read_proxy_roster(proxy, proxy_token):
    """Read the proxy model roster, or None when the proxy is unreachable."""
    if not proxy:
        return None
    request = urllib.request.Request(proxy.rstrip("/") + "/v1/models")
    if proxy_token:
        request.add_header("Authorization", "Bearer " + proxy_token)
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            payload = json.loads(response.read() or b"{}")
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    entries = payload.get("data")
    if not entries:
        return None
    roster = {item.get("id") for item in entries if isinstance(item, dict)}
    roster.discard(None)
    return roster or None


def diagnose(config_path, backend_url, proxy_url, proxy_token):
    problems = []

    # The SNAPSHOT FILE is the artifact being repaired, so it is the primary
    # subject of the diagnosis. Reading the live backend first is wrong: the
    # backend may be serving a different data directory than the file we were
    # handed (a dev backend on :8080 with CANVAS_BACKEND_DATA_DIR pointing
    # elsewhere, a public backend on another data dir, …). Diagnosing the
    # backend then reporting "the snapshot is empty" sends the repair path at
    # the wrong target.
    #
    # The live backend is still consulted, but as a separate signal: it tells
    # us whether the effective (builtin-merged) config agrees.
    file_config, file_error = _read_file_config(config_path) if config_path else (None, "no snapshot path")
    live_config = _read_live_config(backend_url) if backend_url else None

    if file_config is not None:
        config = file_config
        source = "file"
    elif live_config is not None:
        config = live_config
        source = "backend"
    else:
        return {
            "ok": False,
            "source": "none",
            "problems": [file_error or "snapshot has no config object"],
            "counts": {},
        }

    # 1. Local profiles must carry logicalModelId.
    missing_logical = []
    retired_channels = []
    for channel in config.get("channels") or []:
        channel_id = channel.get("id") or ""
        profiles = channel.get("modelProfiles") or []
        if channel_id in ADMISSION_CHANNEL_IDS:
            for profile in profiles:
                if not profile.get("logicalModelId"):
                    missing_logical.append("%s::%s" % (channel_id, profile.get("model")))
        elif str(channel.get("baseUrl", "")).startswith("http://127.0.0.1"):
            retired_channels.append(channel_id)
    if missing_logical:
        problems.append(
            "local profiles without logicalModelId (%d): %s"
            % (len(missing_logical), ", ".join(missing_logical[:8]))
        )
    if retired_channels:
        problems.append("retired local channels still present: %s" % ", ".join(retired_channels))

    # 2. Default selections must resolve to a listed model.
    for capability_key, default_key in CAPABILITY_LISTS:
        value = config.get(default_key)
        listed = config.get(capability_key) or []
        if not value:
            problems.append("%s is empty or null" % default_key)
        elif value not in listed:
            problems.append("%s=%s is not in %s" % (default_key, value, capability_key))

    assistant = config.get("assistantModel")
    if not assistant:
        problems.append("assistantModel is empty or null")
    elif assistant not in (config.get("textModels") or []):
        problems.append("assistantModel=%s is not in textModels" % assistant)

    # 3. Capability lists must not be empty.
    for capability_key, _ in CAPABILITY_LISTS:
        if not (config.get(capability_key) or []):
            problems.append("%s is empty" % capability_key)

    # 4. The proxy roster is the authority on what this box can serve.
    roster = _read_proxy_roster(proxy_url, proxy_token)
    if roster:
        stale = []
        for channel in config.get("channels") or []:
            if not str(channel.get("baseUrl", "")).startswith("http://127.0.0.1"):
                continue
            for profile in channel.get("modelProfiles") or []:
                model = profile.get("model") or ""
                if model and model not in roster:
                    stale.append("%s::%s" % (channel.get("id"), model))
        if stale:
            problems.append(
                "local models the proxy no longer serves (%d): %s"
                % (len(stale), ", ".join(stale[:8]))
            )

    # 5. The backend and the snapshot are separate artifacts. When they
    #    disagree, the picker reads whichever one the running backend serves,
    #    so a healthy snapshot next to an empty effective config is still a
    #    broken picker. Report the divergence instead of silently ignoring it.
    if live_config is not None and source == "file":
        live_problems = []
        for capability_key, default_key in CAPABILITY_LISTS:
            if not live_config.get(default_key):
                live_problems.append(default_key)
        for capability_key, _ in CAPABILITY_LISTS:
            if not (live_config.get(capability_key) or []):
                live_problems.append(capability_key)
        if live_problems:
            problems.append(
                "backend effective config disagrees with the snapshot (missing: %s) — "
                "the running backend is serving a different data directory" % ", ".join(sorted(set(live_problems)))
            )

    return {
        "ok": not problems,
        "source": source,
        "problems": problems,
        "counts": {
            "image": len(config.get("imageModels") or []),
            "video": len(config.get("videoModels") or []),
            "text": len(config.get("textModels") or []),
            "audio": len(config.get("audioModels") or []),
        },
    }


def main(argv):
    if len(argv) != 5:
        print(json.dumps({"ok": False, "problems": ["usage: check.py <config> <backend> <proxy> <token>"]}))
        return 0
    result = diagnose(argv[1], argv[2], argv[3], argv[4])
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
