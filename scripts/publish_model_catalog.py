#!/usr/bin/env python3
"""Publish the proxy's full model roster into the backend's channel config.

The frontend merges the proxy's ``GET /v1/models`` list into the channel
picker, so every model the proxy can serve needs a channel profile with a
matching id — otherwise it shows up as missing or unselectable. This reads
the live config, rebuilds the local (proxy-backed) channels so they cover
the whole proxy roster, and writes the result back through
``PUT /api/workspace/model-config`` with the current ``expectedRevision``
so the revision ledger stays consistent.
"""
import json
import os
import sys
import urllib.error
import urllib.request

PROXY = os.environ.get("CLARKWEITV_PROXY_URL", "http://127.0.0.1:8198")
BACKEND = os.environ.get("CLARKWEITV_BACKEND_URL", "http://127.0.0.1:8080")
TOKEN = ""
for path in ("/tmp/proxy_token.txt",):
    if os.path.exists(path):
        TOKEN = open(path).read().strip()
        break

# capability -> the protocol the backend's admission maps that capability to.
# The local proxy exposes one OpenAI-compatible surface per capability, so the
# protocol follows the capability and not the upstream channel type.
CAPABILITY_PROTOCOL = {
    "image": "openai-image",
    "video": "newapi-channel-2",
    "audio": "openai-audio",
    "text": "chat-completion",
}

# Model id prefix -> capability. The proxy's catalog is the source of truth
# for what exists; this only says which surface each id is served on.
IMAGE_PREFIXES = ("flux-", "z-image-", "sdxl-")
VIDEO_PREFIXES = ("minimax-h3", "wan-")


def capability_of(model_id: str) -> str:
    if model_id.startswith(IMAGE_PREFIXES):
        return "image"
    if model_id.startswith(VIDEO_PREFIXES):
        return "video"
    if model_id.startswith("piper"):
        return "audio"
    return "text"


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read() or b"{}")
            # The backend wraps payloads as { code, data, msg }.
            if isinstance(body, dict) and "data" in body and "code" in body:
                body = body["data"]
            return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, {"raw": exc.read().decode("utf-8", "replace")[:500]}


def put(url, payload, headers=None):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {"raw": exc.read().decode("utf-8", "replace")[:500]}


def main():
    status, body = get(f"{PROXY}/v1/models", {"Authorization": f"Bearer {TOKEN}"})
    if status != 200:
        print(f"proxy /v1/models -> {status}: {body}")
        return 1
    proxy_models = sorted(m["id"] for m in body["data"])

    status, body = get(f"{BACKEND}/api/workspace/model-config")
    if status != 200:
        print(f"backend GET -> {status}: {body}")
        return 1
    revision = body["revision"]
    config = body["config"]

    # Keep the remote/managed channels untouched; only the local channels
    # that point at the proxy are rebuilt.
    managed = [c for c in config.get("channels", []) if c.get("baseUrl") != "http://127.0.0.1:8198"]
    local_ids = [
        c.get("id")
        for c in config.get("channels", [])
        if c.get("baseUrl") == "http://127.0.0.1:8198"
    ]
    print(f"revision={revision} managed_channels={len(managed)} local_channels={local_ids}")

    by_capability = {}
    for model_id in proxy_models:
        by_capability.setdefault(capability_of(model_id), []).append(model_id)

    channel_specs = [
        ("dgx-flux-local", "DGX Spark (FLUX / SDXL / Z-Image)", "image"),
        ("dgx-minimax-local", "DGX Spark (MiniMax H3 / Wan)", "video"),
        ("mac-ollama-local", "Mac Ollama (Text)", "text"),
        ("mac-piper-local", "Mac Piper (Speech)", "audio"),
    ]

    built = []
    for channel_id, name, capability in channel_specs:
        models = by_capability.get(capability, [])
        if not models:
            continue
        profiles = [
            {
                "capability": capability,
                "displayName": model_id,
                "logicalModelId": f"{channel_id}::{model_id}",
                "model": model_id,
                "protocol": CAPABILITY_PROTOCOL[capability],
            }
            for model_id in models
        ]
        built.append(
            {
                "apiFormat": "openai",
                "apiKey": "local",
                "baseUrl": "http://127.0.0.1:8198",
                "enabled": True,
                "headers": [],
                "id": channel_id,
                "modelProfiles": profiles,
                "models": models,
                "name": name,
                "pinned": False,
                "scope": "user",
                "secretKey": "",
                "sortOrder": len(built),
            }
        )

    config["channels"] = managed + built

    # Point the capability defaults at the strongest local entries.
    config["imageModel"] = "dgx-flux-local::flux-2-klein"
    config["videoModel"] = "dgx-minimax-local::minimax-h3-fast"
    config["audioModel"] = "mac-piper-local::piper"
    config["assistantModel"] = "mac-ollama-local::qwen3"

    status, body = put(
        f"{BACKEND}/api/workspace/model-config",
        {"config": config, "expectedRevision": revision},
    )
    print(f"PUT -> {status}: {json.dumps(body)[:400]}")
    if status != 200:
        return 1

    status, body = get(f"{BACKEND}/api/workspace/model-config")
    cfg = body["config"]
    total = sum(len(c.get("modelProfiles", [])) for c in cfg.get("channels", []))
    print(f"saved revision={body['revision']} channels={len(cfg['channels'])} profiles={total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
