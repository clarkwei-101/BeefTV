#!/bin/bash
# heal-model-links.sh — verify and repair the local model-link configuration.
#
# WHY THIS EXISTS
#   The model picker is driven by the data-directory snapshot
#   `local-model-config.json`, not by the database (in local mode the
#   `model_channels` / `channel_models` tables are empty and the snapshot is
#   re-read per request). The snapshot carries two things that silently break
#   generation when they go stale:
#
#     1. `modelProfiles[].logicalModelId` — the frontend sends this as the
#        task's `logicalModelId`. The backend resolves a local id through the
#        admission map, which maps the CHANNEL ID to the proxy endpoint. A
#        profile without the field makes the frontend send nothing, and the
#        task is rejected with 「必须指定系统渠道和模型」.
#
#     2. The four default selections (`imageModel` / `videoModel` /
#        `textModel` / `audioModel` plus `assistantModel`) — a null or empty
#        default leaves the picker with nothing selected.
#
#   This script checks both, and repairs them from the proxy's authoritative
#   `GET /v1/models` roster (via scripts/expand_local_model_roster.py).
#
# CONTRACT
#   * Diagnostics go to stderr. The startup path must not be disturbed.
#   * Exit code is ALWAYS 0 unless the caller passes --strict. A healing
#     script that fails the boot is worse than a stale picker.
#   * Never deletes the snapshot, the database, or the .bak rotation. The
#     repair path is a rewrite through the backend API (revision ledger stays
#     consistent) or, when the backend is down, an in-place file rewrite that
#     bumps `revision`.
#   * Backups: the backend already rotates `local-model-config.json.bak` on
#     every save. The file path additionally takes its own timestamped copy
#     before an offline rewrite.
#
# USAGE
#   scripts/heal-model-links.sh [--strict] [--check-only]
#
#   --check-only  Report problems, do not repair.
#   --strict      Exit non-zero when a problem was found (for CI / tests).
#
# ENVIRONMENT
#   CLARKWEITV_BACKEND_URL      backend base URL (default http://127.0.0.1:8080)
#   CLARKWEITV_PROXY_URL        proxy base URL (default http://127.0.0.1:8198)
#   CLARKWEITV_PROXY_TOKEN      proxy access token (the proxy's own credential)
#   CANVAS_ACCESS_TOKEN     deployment access token for the backend write path
#   CLARKWEITV_MODEL_CONFIG     snapshot path override (default: derived below)
#
#   The CLARKWEITV_-prefixed spellings are accepted as legacy aliases.

set -uo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND_URL="${CLARKWEITV_BACKEND_URL:-${BEEFTV_BACKEND_URL:-http://127.0.0.1:8080}}"
PROXY_URL="${CLARKWEITV_PROXY_URL:-${BEEFTV_PROXY_URL:-http://127.0.0.1:8198}}"
PROXY_TOKEN="${CLARKWEITV_PROXY_TOKEN:-${BEEFTV_PROXY_TOKEN:-}}"
ROSTER_SCRIPT="$REPO_DIR/scripts/expand_local_model_roster.py"
CHECK_SCRIPT="$REPO_DIR/scripts/heal_model_links_check.py"

STRICT=0
CHECK_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --strict) STRICT=1 ;;
    --check-only) CHECK_ONLY=1 ;;
    *) echo "heal-model-links: unknown argument '$arg'" >&2 ;;
  esac
done

log() { echo "heal-model-links: $*" >&2; }

# ── Locate the snapshot ────────────────────────────────────────────────────
# The backend reads it from its own data dir. Ask the backend first; fall back
# to the known local data dirs.
resolve_config_path() {
  if [ -n "${CLARKWEITV_MODEL_CONFIG:-${BEEFTV_MODEL_CONFIG:-}}" ]; then
    echo "${CLARKWEITV_MODEL_CONFIG:-${BEEFTV_MODEL_CONFIG:-}}"
    return 0
  fi
  local candidate
  for candidate in \
    "$REPO_DIR/.local/prod-data/local-model-config.json" \
    "$REPO_DIR/backend/data/local-model-config.json" \
    "$HOME/.local/share/clarkwei/data/local-model-config.json" \
    "$HOME/.local/share/beeftv/data/local-model-config.json"
  do
    if [ -f "$candidate" ]; then
      echo "$candidate"
      return 0
    fi
  done
  echo ""
}

CONFIG_PATH="$(resolve_config_path)"

if [ -z "$CONFIG_PATH" ]; then
  log "no local-model-config.json found — nothing to heal"
  exit 0
fi

log "checking $CONFIG_PATH"

# ── Diagnose ───────────────────────────────────────────────────────────────
# The check reads the LIVE backend when it is up, because the snapshot on disk
# and the effective (builtin-merged) config can differ. When the backend is
# down it falls back to the file.
DIAG="$(python3 "$CHECK_SCRIPT" "$CONFIG_PATH" "$BACKEND_URL" "$PROXY_URL" "$PROXY_TOKEN")"

if [ -z "$DIAG" ]; then
  log "diagnosis produced no output — skipping"
  exit 0
fi

echo "$DIAG" >&2

OK="$(printf '%s' "$DIAG" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("ok"))' 2>/dev/null)"
if [ "$OK" = "True" ]; then
  log "model links are complete — no repair needed"
  exit 0
fi

log "model links are incomplete — repair needed"

if [ "$CHECK_ONLY" -eq 1 ]; then
  exit $([ "$STRICT" -eq 1 ] && echo 1 || echo 0)
fi

# ── Repair ─────────────────────────────────────────────────────────────────
# Two write paths, and they repair DIFFERENT things:
#   1. The direct file rewrite fixes the snapshot file itself.
#      A timestamped backup is taken first, because the backend's own .bak
#      rotation does not run when we bypass the backend.
#   2. The backend write path (`PUT /api/workspace/model-config`) keeps the
#      revision ledger consistent and rotates the .bak backup — but it repairs
#      the BACKEND's snapshot.
#
# Both run, then both are re-verified. Repairing the wrong file and reporting
# success is worse than not repairing at all, so success is only reported
# after a fresh check on the same source says "ok".
#
# The checker reads the snapshot file as the subject and reports the live
# backend as a separate signal. Passing an empty backend URL forces file
# mode, which is how we verify a file rewrite without the backend's
# divergence check masking the result.
recheck_file() {
  python3 "$CHECK_SCRIPT" "$CONFIG_PATH" "" "$PROXY_URL" "$PROXY_TOKEN" 2>/dev/null
}

recheck_live() {
  python3 "$CHECK_SCRIPT" "$CONFIG_PATH" "$BACKEND_URL" "$PROXY_URL" "$PROXY_TOKEN" 2>/dev/null
}

is_ok() {
  printf '%s' "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("ok"))' 2>/dev/null
}

REPAIRED=0

# Which artifact is broken? A snapshot that is complete on disk but empty in
# the running backend means the backend serves a DIFFERENT data directory —
# rewriting the healthy snapshot would be pointless churn. Only repair the
# side that is actually broken.
SOURCE="$(printf '%s' "$DIAG" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("source") or "")' 2>/dev/null)"
FILE_BROKEN=1
if [ "$SOURCE" = "file" ]; then
  FILE_PROBLEMS="$(python3 "$CHECK_SCRIPT" "$CONFIG_PATH" "" "$PROXY_URL" "$PROXY_TOKEN" 2>/dev/null)"
  if [ "$(is_ok "$FILE_PROBLEMS")" = "True" ]; then
    FILE_BROKEN=0
  fi
fi

BACKUP="${CONFIG_PATH}.heal-$(date -u +%Y%m%dT%H%M%SZ).bak"
if cp -p "$CONFIG_PATH" "$BACKUP" 2>/dev/null; then
  log "snapshot backup written to $BACKUP"
else
  log "WARNING: could not write a snapshot backup — continuing"
fi

if [ "$FILE_BROKEN" -eq 1 ]; then
  if python3 "$ROSTER_SCRIPT" --file --config "$CONFIG_PATH" \
        --proxy "$PROXY_URL" \
        --proxy-token "$PROXY_TOKEN" >&2; then
    AFTER="$(recheck_file)"
    if [ "$(is_ok "$AFTER")" = "True" ]; then
      log "snapshot rewritten on disk and verified"
      REPAIRED=1
    else
      echo "$AFTER" >&2
      log "snapshot was rewritten but still reports problems — see the diagnosis above"
    fi
  else
    log "direct snapshot rewrite failed"
  fi
else
  log "snapshot on disk is complete — skipping the file rewrite"
fi

# Sync the backend's own view too, so the picker reads the repaired roster.
if python3 "$ROSTER_SCRIPT" --via-api --backend "$BACKEND_URL" \
      --token "${CANVAS_ACCESS_TOKEN:-}" \
      --proxy "$PROXY_URL" \
      --proxy-token "$PROXY_TOKEN" >&2; then
  AFTER="$(recheck_live)"
  if [ "$(is_ok "$AFTER")" = "True" ]; then
    log "backend configuration synced and verified"
    REPAIRED=1
  else
    echo "$AFTER" >&2
    log "backend write path ran but the effective configuration still reports problems"
  fi
else
  log "backend write path unavailable — the snapshot file is the only source of truth here"
fi

if [ "$REPAIRED" -eq 1 ]; then
  exit 0
fi

log "repair did not reach a healthy state — the snapshot was left as it is"
exit $([ "$STRICT" -eq 1 ] && echo 1 || echo 0)
