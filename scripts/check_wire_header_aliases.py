#!/usr/bin/env python3
"""Regression guard for the dual wire-header naming contract.

The rebrand renamed `X-Beeftv-*` to `X-Clarkwei-*`, but both spellings must
stay alive during the transition window:

  * the backend accepts the deployment token under either header name;
  * the frontend sends both, so either backend generation recognizes it;
  * the CORS allowlists list both, so the browser preflight passes against
    a backend that predates the rename.

A rename sweep that rewrites the old spelling everywhere collapses those two
names into one and silently drops the legacy name from the allowlists. The
symptom is a 401 on write paths (or a CORS preflight failure) for users whose
browser or backend was deployed before the rename — which looks like an
expired token, not like a header rename.

This script asserts the contract holds in the working tree.
"""

import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NEW_HEADER = "X-Clarkwei-Access-Token"
OLD_HEADER = "X-Beeftv-Access-Token"

NEW_PROXY_TOKEN = "X-Clarkwei-Token"
OLD_PROXY_TOKEN = "X-Beeftv-Token"

failures = []


def read(rel):
    with open(os.path.join(REPO, rel), "r", encoding="utf-8") as fh:
        return fh.read()


def check(name, condition, detail=""):
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}{(': ' + detail) if detail else ''}")
        failures.append(name)


def main():
    print("wire header dual-naming contract")

    backend = read("backend/internal/handler/access_token.go")
    check(
        "backend declares the new header name",
        f'AccessTokenHeader = "{NEW_HEADER}"' in backend,
        f"expected AccessTokenHeader = {NEW_HEADER!r}",
    )
    check(
        "backend declares the legacy alias",
        f'AccessTokenHeaderAlias = "{OLD_HEADER}"' in backend,
        f"expected AccessTokenHeaderAlias = {OLD_HEADER!r}",
    )
    check(
        "backend alias differs from the canonical name",
        'AccessTokenHeaderAlias = "X-Beeftv-Access-Token"' in backend
        and 'AccessTokenHeader = "X-Clarkwei-Access-Token"' in backend,
        "the two constants must not collapse into the same spelling",
    )

    frontend = read("web/src/services/api/request.ts")
    check(
        "frontend sends the new header name",
        f'ACCESS_TOKEN_HEADER = "{NEW_HEADER}"' in frontend,
    )
    check(
        "frontend sends the legacy alias",
        f'ACCESS_TOKEN_HEADER_ALIAS = "{OLD_HEADER}"' in frontend,
    )

    for rel in (
        "backend/cmd/server/main.go",
        "backend/internal/bootstrap/runtime.go",
    ):
        text = read(rel)
        check(f"{rel} allows the new header", NEW_HEADER in text)
        check(f"{rel} allows the legacy header", OLD_HEADER in text)

    proxy = read("clarkwei_proxy.py")
    check(
        "proxy reads the legacy proxy token header",
        f'"{OLD_PROXY_TOKEN.lower()}"' in proxy,
        "the legacy header fallback must survive the rename",
    )
    check(
        "proxy reads the new proxy token header",
        f'"{NEW_PROXY_TOKEN.lower()}"' in proxy,
    )
    check(
        "proxy CORS allowlist lists the legacy header",
        OLD_PROXY_TOKEN in proxy,
    )
    check(
        "proxy CORS allowlist lists the new header",
        NEW_PROXY_TOKEN in proxy,
    )
    check(
        "proxy allowlist has no duplicated entry",
        not re.search(r"X-Clarkwei-Token,\s*X-Clarkwei-Token", proxy),
        "a collapsed alias shows up as the same name twice",
    )

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s) failed")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
