#!/usr/bin/env python3
"""Expand the live local-model-config.json roster.

The clarkweiTV UI model picker is driven entirely by the channel `modelProfiles`
in the data-directory snapshot (`local-model-config.json`), NOT by the
database — in local mode `model_channels` / `channel_models` are empty and
the snapshot is re-read per request. This script rewrites that snapshot with
the full model roster across every capability.

Rules that the rewrite must preserve:
  * Every channel keeps its existing `id`, `baseUrl`, `sortOrder`, `scope`.
  * `protocol` values stay exactly as they are: video channels must keep
    `newapi-channel-2` (the proxy exposes `POST /v1/video/generations`, not
    `POST /v1/videos`), image channels keep `openai`.
  * `logicalModelId` is always `<channelId>::<model>`.
  * The top-level `model` / `imageModels` / `videoModels` / `textModels` /
    `audioModels` selections are recomputed from the profiles so the picker
    defaults still point at something that exists.

Two write modes:

  * ``--via-api`` (default) reads the current config with
    ``GET /api/workspace/model-config``, rewrites the roster and writes it
    back with ``PUT`` carrying ``expectedRevision``. The revision ledger
    stays consistent, and a concurrent edit surfaces as HTTP 409 instead of
    silently clobbering it.
  * The direct file write is the fallback for a backend that is not running
    yet (first boot). It bumps ``revision`` in the snapshot so the ledger
    does not drift.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

CONFIG = Path.home() / ".local/share/clarkwei/data/local-model-config.json"
DEFAULT_BACKEND = "http://127.0.0.1:18080"


# Reference capability per proxy model id. Mirrors
# ``MODEL_REFERENCE_SUPPORT`` in clarkwei_proxy.py — the proxy is the runtime
# authority, this table is the display/enforcement mirror in the roster.
# multi = chains N references, single = one reference, none = pure text-to-X.
REF_SUPPORT = {
    # Image — FLUX.2 Dev is the only multi-reference image model on the box.
    "flux-2-dev": ("多参考", 16),
    "flux-2-dev-hd": ("多参考", 16),
    # Image — FLUX 3 Image Klein (5.6B): text-to-image plus single/multi-
    # reference editing in one checkpoint (up to 10 references).
    "flux-3-klein": ("多参考", 10),
    "flux-3-klein-hd": ("多参考", 10),
    # Image — distilled pure txt2img.
    "flux-2-klein": ("无参考", 0),
    "flux-2-klein-hd": ("无参考", 0),
    "krea-2-turbo": ("无参考", 0),
    "krea-2-turbo-hd": ("无参考", 0),
    "z-image-turbo": ("无参考", 0),
    "z-image-turbo-hd": ("无参考", 0),
    # Video — ref2v takes 3-9 references; the rest take first/last frame.
    "minimax-h3-ref2v": ("多参考", 9),
    "minimax-h3": ("单参考", 2),
    "minimax-h3-fast": ("单参考", 2),
    "minimax-h3-quality": ("单参考", 2),
    "wan-2.2-i2v": ("单参考", 2),
    "wan-2.1-t2v": ("无参考", 0),
    "wan-2.1-t2v-fast": ("无参考", 0),
    "wan-2.2-t2v": ("无参考", 0),
    # Text — vision-language models take attached images; pure LLMs do not.
    "qwen2.5vl": ("多参考", 16),
    "qwen2.5vl-3b": ("多参考", 16),
    "qwen3": ("无参考", 0),
    "emotional-qwen3": ("无参考", 0),
    "emotional-qwen3-v3": ("无参考", 0),
    "emotional-qwen3-enhanced": ("无参考", 0),
    "emotional-companion": ("无参考", 0),
    "furina": ("无参考", 0),
    # Audio — Piper TTS is text-in only.
    "piper": ("无参考", 0),
    "piper-chaowen": ("无参考", 0),
    "piper-xiaoya": ("无参考", 0),
}


def ref_support(model_id: str) -> dict:
    """Return the reference label and maxImages for a proxy model id."""
    lowered = (model_id or "").lower()
    if lowered in REF_SUPPORT:
        label, cap = REF_SUPPORT[lowered]
        return {"label": label, "maxImages": cap}
    if lowered.startswith("piper-aishell-"):
        return {"label": "无参考", "maxImages": 0}
    return {"label": "单参考", "maxImages": 1}


def profile(capability, display, model, protocol, channel_id):
    ref = ref_support(model)
    base = str(display or "")
    # Strip a stale "[xx] " prefix so re-runs stay idempotent.
    if base.startswith("[") and "] " in base:
        base = base.split("] ", 1)[1]
    entry = {
        "capability": capability,
        "displayName": f"[{ref['label']}] {base}",
        "model": model,
        "protocol": protocol,
        "logicalModelId": f"{channel_id}::{model}",
    }
    cap = ref["maxImages"]
    if capability == "image":
        entry["capabilityConfig"] = {
            "version": 1,
            "image": {"references": {"maxImages": cap}},
        }
    elif capability == "video":
        entry["capabilityConfig"] = {
            "version": 1,
            "video": {"references": {"maxImages": cap}},
        }
    elif capability == "text":
        entry["capabilityConfig"] = {
            "version": 1,
            "text": {"references": {"maxImages": cap}},
        }
    elif capability == "audio":
        entry["capabilityConfig"] = {
            "version": 1,
            "audio": {"references": {"maxImages": cap}},
        }
    return entry


# The proxy exposes one OpenAI-compatible surface per capability, and the
# backend's admission maps each capability onto a fixed protocol. The
# protocol therefore follows the capability, not the upstream channel type.
CAPABILITY_PROTOCOL = {
    "image": "openai-image",
    "video": "newapi-channel-2",
    "audio": "openai-audio",
    "text": "chat-completion",
}

# Which capability serves a given proxy model id. The proxy's own
# ``GET /v1/models`` is the authority on what exists; this only says which
# surface each id is reached through.
IMAGE_PREFIXES = ("flux-", "z-image-", "krea")
VIDEO_PREFIXES = ("minimax-h3", "wan-")
AUDIO_PREFIXES = ("piper",)


def capability_of(model_id: str) -> str:
    lowered = model_id.lower()
    if lowered.startswith(IMAGE_PREFIXES):
        return "image"
    if lowered.startswith(VIDEO_PREFIXES):
        return "video"
    if lowered.startswith(AUDIO_PREFIXES):
        return "audio"
    return "text"


def fetch_proxy_roster(proxy_url: str, token: str = "") -> dict:
    """Read the live model roster from the proxy's ``GET /v1/models``.

    The frontend merges this list into the channel picker, so a model the
    proxy serves but the snapshot does not describe shows up as missing or
    unselectable. The proxy is the authority on what the box can actually
    run, which is why the roster is read from it rather than hard-coded here.
    """
    request = urllib.request.Request(
        proxy_url.rstrip("/") + "/v1/models", headers={"Authorization": f"Bearer {token}"}
        if token
        else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"proxy roster unavailable at {proxy_url}: {exc}", file=sys.stderr)
        return {}

    entries = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        return {}
    return {entry["id"]: entry.get("owned_by", "") for entry in entries if entry.get("id")}


def rewrite_roster(config: dict, roster: dict | None = None) -> dict:
    """Return ``config`` with the local model roster applied.

    The roster is read from the proxy's ``GET /v1/models`` when available, so
    the picker offers every model the box can actually serve. The proxy is
    the authority on that: a hard-coded list here would drift from the
    installed weights and the frontend would show entries that cannot run
    (or hide ones that can).

    When the proxy cannot be reached, the script falls back to **one model
    per capability**, the strongest one available on the DGX Spark / Mac
    Studio:

      * image  — FLUX.2 Klein 4B. The newest architecture on the box and the
        fastest quality tier (measured 1024x1024 in ~6 s). It is *not* a FLUX.1
        checkpoint swap: the CLIP loader wants ``type="flux2"``, the latent is
        the 128-channel ``EmptyFlux2LatentImage`` and its VAE is
        ``flux2-vae.safetensors`` — pairing it with FLUX.1's ``ae.safetensors``
        decodes to noise instead of raising an error.
      * video  — MiniMax H3 on the 4-step turbo LoRA. The base checkpoint runs
        30 steps and measured 1284 s per 6-second clip on the Spark; the turbo
        profile measures ~218 s for the same clip, a 5.9x difference on the
        single shared ComfyUI queue.
      * audio  — Piper TTS (Huayan voice), the local rhasspy/piper binary.
      * text   — Qwen3 8B via Ollama. The assistant needs a text model even
        though the request is about the three media capabilities.
    """
    local_channels = [
        c for c in config["channels"]
        if str(c.get("baseUrl", "")).startswith("http://127.0.0.1")
    ]

    # The channel id is not stable across config rewrites — the video channel
    # has been seen as both ``minimax-h3-local`` and ``dgx-minimax-local``.
    # Identify each local channel by the capability it already carries rather
    # than by its id, so a renamed channel is still recognised.
    #
    # The channel must also be reachable by the backend admission map (see
    # resolveLocalModelSelection in
    # backend/internal/modelcatalog/admission.go). A channel id the admission
    # map does not know is dropped from the roster, so its model ids must not
    # keep winning the "first channel with this capability" lookup either —
    # otherwise a retired channel such as ``dgx-deepseek-local`` keeps
    # claiming the text capability and the rewritten channel never receives
    # the models.
    ADMISSION_CHANNEL_IDS = {
        "dgx-flux-local",
        "dgx-sdxl-local",
        "minimax-h3-local",
        "dgx-minimax-local",
        "dgx-wan-local",
        "mac-ollama-local",
        "mac-piper-local",
    }

    def channel_for(capability, fallback_id=None):
        # The canonical id wins first so the snapshot stays stable across
        # rewrites — the watchdog and the frontend both key off
        # ``minimax-h3-local::minimax-h3-fast``.
        if fallback_id:
            for channel in local_channels:
                if channel.get("id") == fallback_id:
                    return channel
        # Otherwise fall back to any channel that already carries the
        # capability. The id is not stable across config rewrites — the video
        # channel has been seen as both ``minimax-h3-local`` and
        # ``dgx-minimax-local`` — so capability is the reliable signal.
        for channel in local_channels:
            if channel.get("id") not in ADMISSION_CHANNEL_IDS:
                continue
            for prof in channel.get("modelProfiles") or []:
                if prof.get("capability") == capability:
                    return channel
        return None

    def ensure_channel(channel_id, name, sort_order):
        """Return the local channel with ``channel_id``, creating it if absent.

        The video channel in particular can disappear from the snapshot when a
        previous rewrite dropped every empty local channel. Without this the
        script would silently produce a config with no video model at all.
        """
        for channel in local_channels:
            if channel.get("id") == channel_id:
                return channel
        channel = {
            "id": channel_id,
            "name": name,
            "baseUrl": "http://127.0.0.1:8198",
            "protocol": "openai",
            "scope": "local",
            "sortOrder": sort_order,
            "apiKey": "local",
            "modelProfiles": [],
            "models": [],
        }
        config["channels"].append(channel)
        local_channels.append(channel)
        return channel

    # Group the proxy roster by capability so every channel carries the whole
    # slice of models it can actually serve.
    by_capability: dict[str, list[str]] = {}
    for model_id in (roster or {}):
        by_capability.setdefault(capability_of(model_id), []).append(model_id)
    for models in by_capability.values():
        models.sort()

    # The fallback roster keeps the historical one-model-per-capability shape
    # so a proxy outage degrades to a working (if smaller) picker.
    if not by_capability:
        by_capability = {
            "image": ["flux-2-klein"],
            "video": ["minimax-h3-fast"],
            "audio": ["piper"],
            "text": ["qwen3"],
        }

    CHANNEL_SPECS = [
        ("dgx-flux-local", "FLUX.2 Klein 4B (DGX Spark)", "image", 10),
        ("minimax-h3-local", "MiniMax H3 (DGX Spark)", "video", 30),
        ("mac-piper-local", "Piper TTS (Mac Studio)", "audio", 40),
        ("mac-ollama-local", "Ollama (Mac Studio)", "text", 20),
    ]

    for channel_id, name, capability, sort_order in CHANNEL_SPECS:
        models = by_capability.get(capability) or []
        if not models:
            continue
        channel = channel_for(capability, channel_id) or ensure_channel(
            channel_id, name, sort_order
        )
        channel["name"] = name
        channel["modelProfiles"] = [
            profile(capability, model_id, model_id, CAPABILITY_PROTOCOL[capability], channel["id"])
            for model_id in models
        ]
        channel["models"] = list(models)

    # A LOCAL channel whose id the admission map does not know is retired, and a
    # local model the proxy no longer serves is dead too. Both are pruned here
    # so the picker never offers an entry that cannot run.
    #
    # The proxy is the authority on what this box can actually serve. A model
    # that was retired upstream (FLUX.1 / SDXL left the roster on 2026-11-24)
    # but is still sitting in the snapshot as ``dgx-sdxl-local::sdxl-base``
    # shows up in the picker, gets selected, and then fails at generation time
    # with an upstream error that says nothing about the real cause.
    if roster:
        for channel in list(local_channels):
            if channel.get("id") not in ADMISSION_CHANNEL_IDS:
                channel["modelProfiles"] = []
                channel["models"] = []
                continue
            kept = [
                prof
                for prof in (channel.get("modelProfiles") or [])
                if (prof.get("model") or "") in roster
            ]
            if len(kept) != len(channel.get("modelProfiles") or []):
                dropped = [
                    prof.get("model")
                    for prof in (channel.get("modelProfiles") or [])
                    if (prof.get("model") or "") not in roster
                ]
                print(
                    "dropping retired local models from {}: {}".format(
                        channel.get("id"), ", ".join(str(m) for m in dropped)
                    ),
                    file=sys.stderr,
                )
                channel["modelProfiles"] = kept
                channel["models"] = [
                    prof.get("model") for prof in kept if prof.get("model")
                ]
            elif not kept:
                channel["models"] = []
    config["channels"] = [
        c for c in config["channels"]
        if not (
            str(c.get("baseUrl", "")).startswith("http://127.0.0.1")
            and (
                not c.get("modelProfiles")
                or c.get("id") not in ADMISSION_CHANNEL_IDS
            )
        )
    ]

    # ── Recompute the top-level capability selections ──────────────────────
    # The capability lists are rebuilt from the profiles, so every entry has
    # to carry a channel-qualified id. A hand-edited or older snapshot can hold
    # profiles without a ``logicalModelId``, and indexing it directly raised
    # ``KeyError: 'logicalModelId'`` — which aborted the whole rewrite and
    # left the snapshot frozen on the stale roster.
    #
    # Only LOCAL channels get ``logicalModelId`` written back into the profile.
    # The frontend sends that field as the task's ``logicalModelId``, and the
    # backend resolves local ids through the admission map (proxy endpoint per
    # channel id) while hosted ids go through the logical-model catalog. A
    # hosted channel such as ``beefapi`` has no row in ``logical_models``, so
    # writing ``beefapi::<model>`` into its profile would turn every cloud
    # request into "模型目录已更新，请重新选择". The cloud path relies on the
    # managed credential reference instead.
    by_capability = {}
    for channel in config["channels"]:
        channel_id = channel.get("id") or ""
        is_local = channel_id in ADMISSION_CHANNEL_IDS
        for prof in channel.get("modelProfiles") or []:
            logical = prof.get("logicalModelId")
            if not logical:
                model_key = prof.get("model") or ""
                if not channel_id or not model_key:
                    continue
                logical = f"{channel_id}::{model_key}"
                if is_local:
                    prof["logicalModelId"] = logical
            capability = prof.get("capability")
            if not capability:
                continue
            by_capability.setdefault(capability, []).append(logical)

    image_models = by_capability.get("image", [])
    video_models = by_capability.get("video", [])
    text_models = by_capability.get("text", [])
    audio_models = by_capability.get("audio", [])

    config["imageModels"] = image_models
    config["videoModels"] = video_models
    config["textModels"] = text_models
    config["audioModels"] = audio_models

    # The defaults must point at a profile that actually exists. The channel
    # id is not stable across config rewrites (the video channel has been seen
    # as both ``minimax-h3-local`` and ``dgx-minimax-local``), so the default
    # is resolved from the live profile list rather than hard-coded.
    def default_for(capability, preferred_model):
        candidates = by_capability.get(capability) or []
        for logical in candidates:
            if logical.endswith("::" + preferred_model):
                return logical
        return candidates[0] if candidates else ""

    config["imageModel"] = default_for("image", "flux-2-klein")
    config["model"] = default_for("video", "minimax-h3-fast")
    config["videoModel"] = default_for("video", "minimax-h3-fast")
    config["textModel"] = default_for("text", "qwen3")
    config["assistantModel"] = default_for("text", "qwen3")
    config["audioModel"] = default_for("audio", "piper")
    config["models"] = image_models + video_models + text_models + audio_models

    return {
        "image": len(image_models),
        "video": len(video_models),
        "text": len(text_models),
        "audio": len(audio_models),
        "channels": len(config["channels"]),
    }


def _api_request(base: str, method: str, path: str, payload=None, token: str = ""):
    url = base.rstrip("/") + path
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Beeftv-Access-Token"] = token
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def write_via_api(base: str, token: str, roster: dict | None = None) -> int:
    """Rewrite the roster through the backend so the revision ledger stays correct."""
    envelope = _api_request(base, "GET", "/api/workspace/model-config", token=token)
    data = envelope.get("data") or envelope
    config = data.get("config")
    if not config:
        print("backend returned no model config", file=sys.stderr)
        return 1
    revision = data.get("revision")
    stats = rewrite_roster(config, roster)
    payload = {"config": config}
    if revision is not None:
        payload["expectedRevision"] = revision
    try:
        _api_request(base, "PUT", "/api/workspace/model-config", payload, token)
    except urllib.error.HTTPError as err:
        if err.code == 409:
            print(
                "model config changed underneath us (409); retry after re-reading the revision",
                file=sys.stderr,
            )
            return 2
        print(f"PUT failed: HTTP {err.code}", file=sys.stderr)
        return 1
    print(
        "channels={channels} image={image} video={video} text={text} audio={audio} (via API, revision {rev})".format(
            rev=revision, **stats
        )
    )
    return 0


def write_to_file(roster: dict | None = None, config_path: Path | None = None) -> int:
    target = Path(config_path) if config_path else CONFIG
    if not target.is_file():
        print(f"missing {target}", file=sys.stderr)
        return 1
    data = json.loads(target.read_text())
    stats = rewrite_roster(data["config"], roster)
    data["revision"] = int(data.get("revision", 0)) + 1
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print(
        "channels={channels} image={image} video={video} text={text} audio={audio} (file)".format(**stats)
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--backend",
        default=os.environ.get("CANVAS_BACKEND_URL", DEFAULT_BACKEND),
        help="backend base URL used by --via-api",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("CANVAS_ACCESS_TOKEN", ""),
        help="deployment access token for the write path",
    )
    parser.add_argument(
        "--via-api",
        action="store_true",
        help="write through PUT /api/workspace/model-config with expectedRevision",
    )
    parser.add_argument(
        "--file",
        action="store_true",
        help="write the snapshot file directly (backend not running yet)",
    )
    parser.add_argument(
        "--proxy",
        default=os.environ.get("CLARKWEITV_PROXY_URL", "http://127.0.0.1:8198"),
        help="proxy base URL whose /v1/models list defines the roster",
    )
    parser.add_argument(
        "--proxy-token",
        default=os.environ.get("CLARKWEITV_PROXY_TOKEN", ""),
        help="proxy access token, when CLARKWEITV_PROXY_TOKEN is set",
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("CLARKWEITV_MODEL_CONFIG_PATH", str(CONFIG)),
        help="snapshot path used by --file (default: the runtime data directory)",
    )
    args = parser.parse_args()

    # The proxy is the authority on which models this box can actually run.
    roster = fetch_proxy_roster(args.proxy, args.proxy_token)
    if roster:
        print(f"proxy roster: {len(roster)} models from {args.proxy}")
    else:
        print(
            "proxy roster unavailable — falling back to the minimal one-per-capability list",
            file=sys.stderr,
        )

    if args.file:
        return write_to_file(roster, Path(args.config))
    try:
        return write_via_api(args.backend, args.token, roster)
    except urllib.error.URLError as err:
        if args.via_api:
            print(f"backend unreachable: {err}", file=sys.stderr)
            return 1
        # Backend not up yet (first boot) — fall back to the snapshot file.
        return write_to_file(roster, Path(args.config))


if __name__ == "__main__":
    raise SystemExit(main())
