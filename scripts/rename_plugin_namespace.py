#!/usr/bin/env python3
"""Rename the plugin protocol namespace and package extension.

beeftv.plugin/v1        -> beeftv.plugin/v1
beeftv.plugin/v2        -> beeftv.plugin/v2
beeftv.plugin/package-v1 -> beeftv.plugin/package-v1
.beeftv-plugin          -> .beeftv-plugin

The backend validator keeps accepting the legacy namespace, so packages
uploaded by an older build still install while the rename rolls out.
"""
import os
import re
import subprocess

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CONTENT_RULES = [
    (re.compile(r"beeftv\.plugin/package-v1"), "beeftv.plugin/package-v1"),
    (re.compile(r"beeftv\.plugin/v1"), "beeftv.plugin/v1"),
    (re.compile(r"beeftv\.plugin/v2"), "beeftv.plugin/v2"),
    (re.compile(r"\.beeftv-plugin"), ".beeftv-plugin"),
]

SKIP = {"docs/release-evidence", ".git", "node_modules", "dist"}


def tracked_files():
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    )
    return [p for p in out.stdout.splitlines() if p]


def is_skipped(path):
    return any(path == s or path.startswith(s + "/") for s in SKIP)


def main():
    changed = []
    for path in tracked_files():
        if is_skipped(path):
            continue
        try:
            with open(os.path.join(REPO, path), "r", encoding="utf-8") as fh:
                original = fh.read()
        except (UnicodeDecodeError, OSError):
            continue
        text = original
        for pattern, replacement in CONTENT_RULES:
            text = pattern.sub(replacement, text)
        if text != original:
            with open(os.path.join(REPO, path), "w", encoding="utf-8") as fh:
                fh.write(text)
            changed.append(path)
    print(f"updated {len(changed)} files")
    for path in changed:
        print("  " + path)


if __name__ == "__main__":
    main()
