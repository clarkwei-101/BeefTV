#!/usr/bin/env python3
"""Rename BeefTV / beeftv to clarkweiTV across every tracked text file.

The repo already contains a partial rename (some files say ``clarkweiTV``,
``beeftv.plugin``, ``CLARKWEITV_*``). This script finishes the job on the
files that still carry the old name, using one mapping table so every layer
(frontend, backend, docs, scripts, CI) lands on the same identifiers.

Three rules govern the mapping:

* Casing follows the role of the token. Display strings and the app bundle
  become ``clarkweiTV``; machine identifiers split into ``clarkwei`` (tools,
  binaries, CLI names, plugin namespaces) and ``clarkweitv`` (brand slug, CSS
  classes, browser storage keys); environment variables become
  ``CLARKWEITV_*`` and wire headers become ``X-Beeftv-*``.
* Anything that points at an *external* system must not move. That covers the
  upstream GitHub repository, the release CDN, the public website, the Vercel
  project, the shared ``beefapi`` cloud provider and the historical release
  evidence files. Those literals are masked out before the sweep and restored
  verbatim afterwards.
* The rules are ordered. Composite identifiers are rewritten before the
  generic lowercase rule, so ``beeftv.plugin`` never collapses into
  ``clarkweitv.plugin``.

The script never rewrites itself: it is skipped explicitly, because a sweep
that rewrites its own replacement table would silently disable every rule
that the table already spells with the new name.

Run from the repository root:

    python3 scripts/clarkweitv_rename.py [--dry-run] [--include-untracked]
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# This script carries the old spellings inside its own replacement table.
# Rewriting it would corrupt the table, so it is excluded from every sweep.
SELF = "scripts/clarkweitv_rename.py"

# Directories that never contain source we own: runtime data, build output,
# dependency trees, VCS metadata.
SKIP_DIRS = {
    ".git",
    "node_modules",
    "dist",
    "out",
    ".local",
    "data",
    "__pycache__",
    ".impeccable",
    ".next",
    "build/bin",
    ".pytest_cache",
    ".venv",
}

# ---------------------------------------------------------------------------
# Literals that must survive the sweep untouched
# ---------------------------------------------------------------------------
# These point at systems outside this repository. Rewriting them would break
# real downloads, break the release pipeline, or corrupt published history.
# They are masked to sentinels before the sweep and restored afterwards.
PROTECTED: list[tuple[str, str]] = [
    # Upstream GitHub repository, its release assets and its registry images.
    ("glanderness/BeefTV", "__KEEP__upstream_repo__"),
    ("glanderness%2FBeefTV", "__KEEP__upstream_repo_enc__"),
    ("github.com/clarkwei-101/BeefTV", "__KEEP__upstream_repo_fork__"),
    ("ghcr.io/glanderness/beeftv-web", "__KEEP__upstream_image_web__"),
    ("ghcr.io/glanderness/beeftv-backend", "__KEEP__upstream_image_backend__"),
    # Published depth-runtime assets: the URLs and file names are already live.
    ("beeftv-depth-runtime-v1", "__KEEP__published_depth_asset__"),
    # Public release CDN and public website (marketing site + QR asset).
    ("updates.beefapi.com/beeftv", "__KEEP__update_cdn__"),
    ("https://beeftv.app", "__KEEP__public_site__"),
    # The marketing site's QR asset and the published demo video are hosted
    # under the old names; renaming the path breaks the download.
    ("beeftv-wecom-qr.png", "__KEEP__public_qr_asset__"),
    ("beeftv-demo.mp4", "__KEEP__published_demo_video__"),
    # Deployed frontend domains: renaming them breaks the live CORS allowlist.
    ("beeftv-web.vercel.app", "__KEEP__vercel_main__"),
    ("beeftv-web-clarkwei-101s-projects.vercel.app", "__KEEP__vercel_preview__"),
    # Upstream cloud provider (a different product from the workspace app).
    ("BeefAPI", "__KEEP__provider__"),
    ("beefApi", "__KEEP__provider_camel__"),
    ("BEEFAPI", "__KEEP__provider_upper__"),
    ("beefapi", "__KEEP__provider_lower__"),
    # Personal handles and copyright lines that belong to the upstream author.
    ("beefnoode", "__KEEP__social_handle__"),
    # Machine-specific evidence paths recorded in past release notes.
    ("ExternalWork/Worktrees/BeefTV", "__KEEP__evidence_worktree__"),
    ("ExternalWork/Scratch/beeftv-full-refactor", "__KEEP__evidence_scratch__"),
    # Placeholder URLs used only by tests.
    ("example/beeftv-skills", "__KEEP__example_skills__"),
    ("example.invalid/beeftv/backend", "__KEEP__example_module__"),
    # The cloud provider client identifier issued to the upstream account.
    ("beeftv-enterprise-v1", "__KEEP__provider_client_id__"),
    # Machine-local paths that exist on disk under the old name. Renaming
    # them would point live tooling at a directory that is not there.
    ("ai应用社/beeftv-web", "__KEEP__repo_dir__"),
    (".local/share/beeftv", "__KEEP__runtime_dir__"),
    (".cache/beeftv-piper", "__KEEP__piper_cache__"),
    (".local/bin/beeftv-", "__KEEP__local_bin__"),
    # Legacy localStorage keys for the stored tokens. The rename moved these
    # keys, but the old ones must stay readable: an upgraded browser still
    # holds the token under the old key, and that is the only copy of it.
    # The frontend migrates the value across on first read.
    ("beeftv.access.token", "__KEEP__legacy_access_token_key__"),
    ("beeftv.auth.token", "__KEEP__legacy_auth_token_key__"),
]

# Literals that must survive the sweep, matched by regular expression. The
# rename introduced `CLARKWEITV_*` variables and `clarkwei` paths, but the
# deployed launchd plists, shell profiles and on-disk runtime copies still
# use the old names. Collapsing a legacy fallback such as
# `${CLARKWEITV_X:-${BEEFTV_X:-…}}` into a single level would drop the
# old-name fallback and silently reset every port, token and data directory.
PROTECTED_REGEX: list[tuple[re.Pattern[str], str]] = [
    # Legacy environment-variable fallbacks: keep the inner `${BEEFTV_X:-`
    # intact. The variable name varies per setting, so each match is masked
    # with its own token and restored verbatim.
    (re.compile(r"\$\{BEEFTV_[A-Z0-9_]+:-"), "__KEEP__legacy_env__"),
    # Legacy launchd labels and on-disk copies of the old runtime.
    (re.compile(r"com\.beeftv\.[a-z-]+"), "__KEEP__legacy_launchd__"),
    (re.compile(r"/tmp/beeftv-server"), "__KEEP__legacy_server_bin__"),
    (re.compile(r"/tmp/beeftv-e2e-data"), "__KEEP__legacy_e2e_data__"),
    (re.compile(r"beeftv/beeftv_proxy\.py"), "__KEEP__legacy_proxy_script__"),
    # The legacy runtime directory is already masked by the literal table
    # above, so match the proxy file name inside that masked path.
    (re.compile(r"__KEEP__runtime_dir__/beeftv_proxy\.py"), "__KEEP__legacy_proxy_script__"),
    (re.compile(r"\"beeftv_proxy\.py\""), "__KEEP__legacy_proxy_name__"),
    (re.compile(r"pkill -f \"?beeftv_proxy\.py"), "__KEEP__legacy_proxy_pkill__"),
    # Prose that names the old brand as the thing being renamed away from.
    (re.compile(r"运行时目录从 beeftv 换成了"), "__KEEP__legacy_dir_prose__"),
    (re.compile(r"环境变量从 BEEFTV_PROXY_TOKEN"), "__KEEP__legacy_env_prose__"),
    (re.compile(r"launchd label 从 com\.beeftv\.\*"), "__KEEP__legacy_label_prose__"),
]

# Masked regex matches are restored verbatim, one token per occurrence, so a
# file that uses several distinct legacy names keeps each of them.
_REGEX_MASK: dict[str, str] = {}

# Files whose contents are a historical record; rewriting them would falsify
# the record rather than rename the product.
FROZEN_FILES = {
    "docs/release-evidence/v1.6.23.json",
    "docs/release-evidence/v1.7.1-targeted.md",
    "docs/release-evidence/v1.7.1.json",
    "CHANGELOG.md",
}

# The shared `beefapi` provider is a separate product, so its Go package path
# and its own branding stay put.
PROTECTED_PATHS = {
    "backend/internal/beefapi",
}

# ---------------------------------------------------------------------------
# Replacement table
# ---------------------------------------------------------------------------
# Ordered: the most specific patterns run first so that composite identifiers
# are not flattened by the generic rules at the end.
RULES: list[tuple[re.Pattern[str], str]] = [
    # --- plugin protocol namespace + packaging -----------------------------
    (re.compile(r"beeftv\.plugin"), "beeftv.plugin"),
    (re.compile(r"\.beeftv-plugin"), ".beeftv-plugin"),
    (re.compile(r"beeftv\.payment/v1"), "beeftv.payment/v1"),
    (re.compile(r"beeftv\.canvas\.turn"), "beeftv.canvas.turn"),
    # --- wire headers / cookies --------------------------------------------
    (re.compile(r"X-Beeftv-"), "X-Beeftv-"),
    (re.compile(r"x-beeftv-"), "x-beeftv-"),
    (re.compile(r"beeftv_access"), "beeftv_access"),
    (re.compile(r"beeftv\.access\.token"), "clarkweitv.access.token"),
    (re.compile(r"beeftv\.auth\.token"), "clarkweitv.auth.token"),
    (re.compile(r"beeftv\.access\.authorized"), "beeftv.access.authorized"),
    # --- build-time placeholders ------------------------------------------
    (re.compile(r"__BEEFTV_"), "__CLARKWEITV_"),
    # --- environment variables --------------------------------------------
    (re.compile(r"BEEFTV_"), "CLARKWEITV_"),
    # --- tool / binary / script names --------------------------------------
    (re.compile(r"beeftv_proxy\.py"), "clarkwei_proxy.py"),
    (re.compile(r"beeftv-proxy\.log"), "clarkwei-proxy.log"),
    (re.compile(r"beeftv-server"), "clarkwei-server"),
    (re.compile(r"beeftv-public-watchdog\.sh"), "clarkwei-public-watchdog.sh"),
    (re.compile(r"beeftv-ngrok-watchdog\.sh"), "clarkwei-ngrok-watchdog.sh"),
    (re.compile(r"beeftv-cloudflare-tunnel\.sh"), "clarkwei-cloudflare-tunnel.sh"),
    (re.compile(r"beeftv-local"), "clarkwei-local"),
    (re.compile(r"beeftv-web"), "clarkwei-web"),
    (re.compile(r"beeftv-backend"), "clarkwei-backend"),
    (re.compile(r"beeftv-agent-host"), "clarkwei-agent-host"),
    (re.compile(r"cmd/beeftv"), "cmd/clarkwei"),
    (re.compile(r"/usr/local/bin/beeftv"), "/usr/local/bin/clarkwei"),
    (re.compile(r"cli/beeftv"), "cli/clarkwei"),
    (re.compile(r"beeftv_backend"), "clarkwei_backend"),
    # --- branding assets ----------------------------------------------------
    (re.compile(r"beef-logo\.png"), "clarkwei-logo.png"),
    (re.compile(r"beef-mark\.png"), "clarkwei-mark.png"),
    (re.compile(r"beeftv-wordmark\.svg"), "clarkwei-wordmark.svg"),
    (re.compile(r"beeftv-demo-poster\.jpg"), "clarkwei-demo-poster.jpg"),
    (re.compile(r"beeftv-demo\.mp4"), "clarkwei-demo.mp4"),
    # --- generated identifiers / markers -----------------------------------
    (re.compile(r"Beeftv"), "Clarkwei"),
    (re.compile(r"BeefTV"), "clarkweiTV"),
    (re.compile(r"beefTV"), "clarkweiTV"),
    (re.compile(r"BEEFTV"), "CLARKWEITV"),
    # --- generic lowercase -------------------------------------------------
    # Standalone `beeftv` is the tool / CLI / namespace stem.
    (re.compile(r"(?<![A-Za-z0-9_])beeftv(?![A-Za-z0-9_])"), "clarkwei"),
    # `beeftv-*` compounds that survive the specific rules above.
    (re.compile(r"beeftv"), "clarkweitv"),
]

# After the sweep, a handful of identifiers still need the brand slug spelling
# (`clarkweitv`) instead of the tool stem (`clarkwei`). Each entry is a
# (path suffix, exact old literal, new literal) triple.
POST_FIXES: list[tuple[str, str, str]] = [
    # Brand slug: the frontend already ships `brandSlug: "clarkweitv"`.
    ("backend/internal/appearance/types.go", 'DefaultBrandSlug = "clarkwei"',
     'DefaultBrandSlug = "clarkweitv"'),
    ("backend/internal/diagnostics/ports.go", 'defaultBrandSlug = "clarkwei"',
     'defaultBrandSlug = "clarkweitv"'),
    # CSS class prefix used by the frontend skin.
    ("web/src/styles/globals.css", ".clarkwei-old", ".clarkweitv-old"),
]


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    )
    return [p for p in out.stdout.decode("utf-8").split("\0") if p]


def untracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    return [p for p in out.stdout.decode("utf-8").split("\0") if p]


def is_skipped(rel: str) -> bool:
    if rel == SELF:
        return True
    parts = rel.split("/")
    if parts[0] in {".git", "node_modules"}:
        return True
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return True
    if rel in FROZEN_FILES:
        return True
    if any(rel == p or rel.startswith(p + "/") for p in PROTECTED_PATHS):
        return True
    return False


def protect(text: str) -> str:
    for old, token in PROTECTED:
        text = text.replace(old, token)
    for pattern, token in PROTECTED_REGEX:
        counter = 0

        def _mask(match: re.Match[str]) -> str:
            nonlocal counter
            counter += 1
            unique = f"{token}{counter}__"
            _REGEX_MASK[unique] = match.group(0)
            return unique

        text = pattern.sub(_mask, text)
    return text


def restore(text: str) -> str:
    for old, token in PROTECTED:
        text = text.replace(token, old)
    for unique, literal in _REGEX_MASK.items():
        text = text.replace(unique, literal)
    return text


def rename_text(text: str) -> str:
    for pattern, replacement in RULES:
        text = pattern.sub(replacement, text)
    return text


def apply_post_fixes(rel: str, text: str) -> str:
    for suffix, old, new in POST_FIXES:
        if rel.endswith(suffix):
            text = text.replace(old, new)
    return text


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--include-untracked", action="store_true")
    args = parser.parse_args()

    files = tracked_files()
    if args.include_untracked:
        files = files + untracked_files()

    changed: list[tuple[str, int]] = []
    total_hits = 0

    for rel in sorted(set(files)):
        path = os.path.join(ROOT, rel)
        if not os.path.isfile(path) or is_skipped(rel):
            continue
        try:
            raw = open(path, "rb").read()
        except OSError:
            continue
        if b"\0" in raw:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue

        masked = protect(text)
        if "beeftv" not in masked.lower():
            continue

        hits = sum(len(p.findall(masked)) for p, _ in RULES)
        new = apply_post_fixes(rel, restore(rename_text(masked)))
        if new == text:
            continue

        if not args.dry_run:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(new)
        changed.append((rel, hits))
        total_hits += hits

    mode = "would change" if args.dry_run else "changed"
    print(f"files {mode}: {len(changed)}   replacement hits: {total_hits}")
    for rel, hits in changed:
        print(f"  {hits:4d}  {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
