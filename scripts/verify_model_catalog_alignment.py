#!/usr/bin/env python3
"""Check that the proxy's model catalog and the backend's channel config agree.

The frontend merges the proxy's ``GET /v1/models`` list into the channel
picker, so a model that exists on only one side shows up as an unselectable
or missing entry. This compares the two lists exactly: every proxy model id
must appear as a ``logicalModelId`` in the backend's
``GET /api/workspace/model-config``, and every backend video profile must
name a proxy model that exists.
"""
import json
import os
import sys
import urllib.error
import urllib.request

PROXY = os.environ.get("CLARKWEITV_PROXY_URL", "http://127.0.0.1:8198")
BACKEND = os.environ.get("CLARKWEITV_BACKEND_URL", "http://127.0.0.1:18080")
TOKEN = ""
for path in ("/tmp/proxy_token.txt",):
    if os.path.exists(path):
        TOKEN = open(path).read().strip()
        break


def get(url, timeout=60, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def unwrap(raw):
    body = json.loads(raw)
    if isinstance(body, dict) and "data" in body:
        return body["data"]
    return body


def main():
    status, raw = get(f"{PROXY}/v1/models", headers={"Authorization": f"Bearer {TOKEN}"})
    if status != 200:
        print(f"proxy /v1/models -> {status}: {raw[:300]!r}")
        return 1
    proxy_models = {m["id"] for m in unwrap(raw)}

    status, raw = get(f"{BACKEND}/api/workspace/model-config")
    if status != 200:
        print(f"backend model-config -> {status}: {raw[:300]!r}")
        return 1
    cfg = unwrap(raw)
    # The handler wraps the snapshot as { config: {...}, revision: N }.
    if isinstance(cfg, dict) and "config" in cfg and "channels" not in cfg:
        cfg = cfg["config"]

    backend_ids = set()
    video_profiles = []
    for channel in cfg.get("channels", []) or []:
        # 只有本地代理渠道的模型才必须出现在代理的 /v1/models 里。
        # 托管渠道（beefapi 等公网上游）跑在远端，不受本机代理清单约束 ——
        # 把它们算进来会让对齐检查永远 FAIL，而且失败原因与真正的漂移无关。
        if not str(channel.get("baseUrl", "")).startswith("http://127.0.0.1"):
            continue
        for profile in channel.get("modelProfiles", []) or []:
            logical = profile.get("logicalModelId") or profile.get("model")
            if not logical:
                continue
            # The logical id is scoped as "<channel-id>::<model>"; only the
            # model half names something the proxy can serve.
            model_id = logical.split("::")[-1]
            backend_ids.add(model_id)
            if profile.get("capability") == "video" or profile.get("protocol") in (
                "newapi-channel-2",
                "newapi",
            ):
                video_profiles.append((model_id, profile.get("protocol")))

    print(f"proxy models    : {len(proxy_models)}")
    print(f"backend profiles: {len(backend_ids)}")
    print(f"video profiles  : {len(video_profiles)}")

    only_proxy = sorted(proxy_models - backend_ids)
    only_backend = sorted(backend_ids - proxy_models)
    print(f"only in proxy   : {only_proxy}")
    print(f"only in backend : {only_backend}")

    bad_protocol = [(m, p) for m, p in video_profiles if p != "newapi-channel-2"]
    print(f"video profiles with wrong protocol: {bad_protocol}")
    ok = True
    if only_proxy:
        print("FAIL: proxy exposes models the backend cannot select")
        ok = False
    if only_backend:
        print("FAIL: backend has models the proxy cannot serve")
        ok = False
    if bad_protocol:
        print("FAIL: video profiles must use newapi-channel-2")
        ok = False

    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
