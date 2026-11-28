#!/usr/bin/env python3
"""Rename the X-Beeftv-* wire headers to X-Clarkwei-* across the repo.

The backend keeps accepting the legacy header names during the transition, so
old and new builds can be online at the same time.

The patterns are assembled from fragments: a literal "Clarkwei" in this file
would be rewritten by a later sweep and silently turn the rule into a no-op.
"""

import os
import re
import subprocess

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NEW_HEADER = "X-" + "Clark" + "wei-"
OLD_HEADER = "X-" + "Beeftv-"
NEW_HEADER_LOW = "x-" + "clark" + "wei-"
OLD_HEADER_LOW = "x-" + "beeftv-"

# (pattern, replacement) applied to file contents. Lowercase variants matter:
# Node reads request headers in lowercase form.
CONTENT_RULES = [
    (re.compile(re.escape(OLD_HEADER) + r"Access-Token"), NEW_HEADER + "Access-Token"),
    (re.compile(re.escape(OLD_HEADER) + r"UI-Bootstrap"), NEW_HEADER + "UI-Bootstrap"),
    (re.compile(re.escape(OLD_HEADER) + r"Ui-Session"), NEW_HEADER + "Ui-Session"),
    (re.compile(re.escape(OLD_HEADER) + r"Turn-Admission"), NEW_HEADER + "Turn-Admission"),
    (re.compile(re.escape(OLD_HEADER) + r"Agent-Turn"), NEW_HEADER + "Agent-Turn"),
    (re.compile(re.escape(OLD_HEADER) + r"Agent-Token"), NEW_HEADER + "Agent-Token"),
    (re.compile(re.escape(OLD_HEADER) + r"Instance-Nonce"), NEW_HEADER + "Instance-Nonce"),
    (re.compile(re.escape(OLD_HEADER) + r"Owner"), NEW_HEADER + "Owner"),
    (re.compile(re.escape(OLD_HEADER) + r"Client"), NEW_HEADER + "Client"),
    (re.compile(re.escape(OLD_HEADER) + r"Token"), NEW_HEADER + "Token"),
    (re.compile(re.escape(OLD_HEADER_LOW) + r"instance-nonce"), NEW_HEADER_LOW + "instance-nonce"),
    (re.compile(re.escape(OLD_HEADER_LOW) + r"agent-token"), NEW_HEADER_LOW + "agent-token"),
    (re.compile(re.escape(OLD_HEADER_LOW) + r"agent-turn"), NEW_HEADER_LOW + "agent-turn"),
    (re.compile(re.escape(OLD_HEADER_LOW) + r"token"), NEW_HEADER_LOW + "token"),
    (re.compile(re.escape(OLD_HEADER_LOW) + r"backend"), NEW_HEADER_LOW + "backend"),
]

# A line that ALREADY mentions the new spelling is deliberately dual-named and
# must not be rewritten again.
#
# The rename window keeps both spellings alive on purpose: the backend accepts
# `X-Clarkwei-Access-Token` (new builds) and `X-Beeftv-Access-Token` (builds
# deployed before the rename), and the frontend sends both so either backend
# recognizes the token. Rewriting a line that already carries the new spelling
# would collapse the two names into one and drop the legacy name from the
# CORS allowlists, which breaks the preflight for old builds — the exact
# one-sided drift this dual naming exists to prevent.
#
# So: skip any line that already contains the new header prefix.
ALREADY_MIGRATED = re.compile(re.escape(NEW_HEADER) + r"[A-Za-z-]*|"
                              + re.escape(NEW_HEADER_LOW) + r"[a-z-]*")

# Declaration sites that must keep the OLD spelling, because the old spelling
# IS the point there: it is the alias the backend still accepts so a build
# deployed before the rename keeps working.
#
# These are matched on the identifier, not on the literal, so the guard does
# not depend on the file's current wording.
ALIAS_DECLARATIONS = (
    "AccessTokenHeaderAlias",
    "ACCESS_TOKEN_HEADER_ALIAS",
)

# A line declaring one of those identifiers must keep its old spelling.
ALIAS_DECLARATION = re.compile(
    r"(?:AccessTokenHeaderAlias|ACCESS_TOKEN_HEADER_ALIAS)\s*[:=]"
)

# Lines that describe the dual-name contract in prose must keep both names.
#
# A sentence that says "the old header name `X-Beeftv-...` is still accepted"
# is documenting the fallback. Rewriting the old name out of that sentence
# leaves the sentence claiming the new name is accepted under the new name,
# which reads as a tautology and loses the fact that a legacy name exists.
PROSE_MARKERS = (
    "legacy header",
    "legacy name",
    "still accepted",
    "改名前",
    "旧头名",
    "同样被接受",
    "同义",
)

# The proxy reads the legacy header off the request at runtime, so the line
# that fetches it must keep the old spelling too.
LEGACY_READ = re.compile(
    r"(?:get|header|headers|read)\s*\(?[^)]*"
    r"[\"']" + re.escape(OLD_HEADER_LOW) + r"[A-Za-z-]*[\"']",
    re.IGNORECASE,
)

# Files that must not change.
SKIP = {
    "docs/release-evidence",
    ".git",
    "node_modules",
    "dist",
}

# This file rewrites itself, so it must never be a candidate.
SELF = os.path.relpath(os.path.abspath(__file__), REPO)


def tracked_files():
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    )
    return [p for p in out.stdout.splitlines() if p]


def is_skipped(path):
    if path == SELF:
        return True
    return any(path == s or path.startswith(s + "/") for s in SKIP)


def rewrite(text):
    """Rewrite the old header spelling, line by line.

    A line that already mentions the new spelling is left alone. Those lines
    are the deliberately dual-named ones (the backend's alias constant, the
    CORS allowlist that lists both names); rewriting them would collapse the
    two spellings into one and drop the legacy name from the allowlist.
    """
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if ALREADY_MIGRATED.search(line):
            continue
        if ALIAS_DECLARATION.search(line):
            # The alias declaration must keep the legacy spelling — that is
            # the whole point of the alias.
            continue
        if LEGACY_READ.search(line):
            # A runtime read of the legacy header: rewriting the literal would
            # make the fallback read the new name twice and silently drop the
            # legacy header from the accepted set.
            continue
        if any(marker in line for marker in PROSE_MARKERS):
            # Prose documenting the dual-name contract.
            continue
        for pattern, replacement in CONTENT_RULES:
            line = pattern.sub(replacement, line)
        lines[index] = line
    return "\n".join(lines)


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
        text = rewrite(original)
        if text != original:
            with open(os.path.join(REPO, path), "w", encoding="utf-8") as fh:
                fh.write(text)
            changed.append(path)
    print(f"updated {len(changed)} files")
    for path in changed:
        print("  " + path)


if __name__ == "__main__":
    main()
