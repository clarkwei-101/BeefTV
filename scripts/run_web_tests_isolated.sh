#!/usr/bin/env bash
# Run every Bun test file in its own process.
#
# Bun's module mock registry and its keep-alive HTTP client are process-wide.
# Running all 445 files in one process leaks ~33 GB of RSS (observed OOM
# segfault), and running them in batches leaks mocks across files, which makes
# unrelated suites fail at pristine git HEAD. One process per file is the only
# arrangement that is both memory-safe and mock-clean.
#
# Browser suites (*.browser.test.ts) need a real browser and are driven by the
# same loop; they are reported separately so a browser-driver failure is not
# mistaken for a logic failure.
set -u
cd "$(dirname "$0")/../web" || exit 1

PASS=0
FAIL=0
FAILED_FILES=""
BROWSER_PASS=0
BROWSER_FAIL=0
BROWSER_FAILED_FILES=""

for file in $(ls test/*.test.ts test/*.test.tsx 2>/dev/null | sort); do
  base=$(basename "$file")
  if [ -n "${ONLY_PATTERN:-}" ]; then
    case "$base" in
      $ONLY_PATTERN) ;;
      *) continue ;;
    esac
  fi

  out=$(bun test "$file" 2>&1)
  code=$?
  if [ $code -eq 0 ]; then
    PASS=$((PASS + 1))
  else
    if echo "$base" | grep -q "browser"; then
      BROWSER_FAIL=$((BROWSER_FAIL + 1))
      BROWSER_FAILED_FILES="$BROWSER_FAILED_FILES $file"
    else
      FAIL=$((FAIL + 1))
      FAILED_FILES="$FAILED_FILES $file"
    fi
    echo "FAILED $file"
    echo "$out" | tail -25
  fi

  total=$((PASS + FAIL + BROWSER_PASS + BROWSER_FAIL))
  if [ $((total % 50)) -eq 0 ]; then
    echo "... progress: pass=$PASS fail=$FAIL browser_pass=$BROWSER_PASS browser_fail=$BROWSER_FAIL"
  fi
done

echo "================ SUMMARY ================"
echo "non-browser: pass=$PASS fail=$FAIL"
echo "browser:     pass=$BROWSER_PASS fail=$BROWSER_FAIL"
[ -n "$FAILED_FILES" ] && echo "failed files:$FAILED_FILES"
[ -n "$BROWSER_FAILED_FILES" ] && echo "failed browser files:$BROWSER_FAILED_FILES"
