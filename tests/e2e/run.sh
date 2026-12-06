#!/usr/bin/env bash
# Runs the end-to-end test (tests/e2e/test_studio_live.py): a Forge server
# built from source and configured as Rustic Studio configures it installs
# Todo and Multi-LLM from a local store and runs them. `make e2e` runs this.
#
#   FORGE_SRC          a Forge checkout (default ../forge); its forge-go is
#                      built and its forge-python is the agents' rusticai-forge
#   STUDIO_RESOURCES   Rustic Studio's electron-resources folder (default
#                      ../rustic-ui/electron-resources): its Forge
#                      configuration, built-in implementations and platform
#                      catalog
#   E2E_UV_CACHE       uv cache for the agents' environments (default: uv's
#                      own, so packages already downloaded are reused)
#   E2E_KEEP=1         keep the temporary folder (Forge home, store, packages)
#   PYTEST_ARGS        extra pytest arguments, such as -k multi_llm
#
# It skips, and exits 0, when uv, Python 3.13, Go or either checkout is
# missing. Forge's log is copied to build/e2e/forge.log.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
FORGE_SRC="${FORGE_SRC:-$root/../forge}"
STUDIO_RESOURCES="${STUDIO_RESOURCES:-$root/../rustic-ui/electron-resources}"

skip() {
  echo "e2e: SKIPPED: $*" >&2
  exit 0
}

command -v uv >/dev/null 2>&1 || skip "uv is not installed (https://docs.astral.sh/uv/)"
uv python find 3.13 >/dev/null 2>&1 || skip "Python 3.13 is not installed (uv python install 3.13)"
command -v go >/dev/null 2>&1 || skip "Go is not installed; it builds Forge from FORGE_SRC"
[ -f "$FORGE_SRC/forge-go/main.go" ] || skip "no Forge checkout at $FORGE_SRC (set FORGE_SRC)"
[ -f "$STUDIO_RESOURCES/rustic-seed/agents.json" ] && [ -d "$STUDIO_RESOURCES/rustic-forge-conf/implementations" ] ||
  skip "no Rustic Studio resources at $STUDIO_RESOURCES (set STUDIO_RESOURCES to rustic-ui/electron-resources)"

FORGE_SRC="$(cd "$FORGE_SRC" && pwd)"
STUDIO_RESOURCES="$(cd "$STUDIO_RESOURCES" && pwd)"
tmp="$(mktemp -d "${TMPDIR:-/tmp}/rustic-e2e.XXXXXX")"
logs="$root/build/e2e"
mkdir -p "$logs"
pidfile="$tmp/forge.pid"

cleanup() {
  status=$?
  # The test stops Forge itself; this is for when it was killed first.
  if [ -s "$pidfile" ]; then
    pid="$(cat "$pidfile")"
    if kill -0 "$pid" 2>/dev/null; then
      kill -TERM "-$pid" 2>/dev/null || true
      for _ in $(seq 1 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
      kill -KILL "-$pid" 2>/dev/null || true
    fi
  fi
  # The supervisor runs each agent in a process group of its own, so the
  # server's group misses them: stop whatever still runs from the Forge home.
  if pkill -TERM -f "$tmp/forge-home" 2>/dev/null; then
    sleep 3
    pkill -KILL -f "$tmp/forge-home" 2>/dev/null || true
  fi
  [ -f "$tmp/forge.log" ] && cp "$tmp/forge.log" "$logs/forge.log"
  if [ "${E2E_KEEP:-}" = 1 ]; then
    echo "e2e: kept $tmp" >&2
  else
    rm -rf "$tmp"
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

started=$(date +%s)
echo "e2e: building Forge from $FORGE_SRC/forge-go" >&2
(cd "$FORGE_SRC/forge-go" && go build -o "$tmp/forge" .)

cd "$root"
E2E_FORGE="$tmp/forge" \
E2E_FORGE_PYTHON="$FORGE_SRC/forge-python" \
E2E_STUDIO_RESOURCES="$STUDIO_RESOURCES" \
E2E_TMP="$tmp" \
E2E_LOG="$tmp/forge.log" \
E2E_PIDFILE="$pidfile" \
E2E_UV_CACHE="${E2E_UV_CACHE:-$(uv cache dir)}" \
  uv run --no-project --python 3.13 \
    --with 'pytest==8.4.2' --with 'pyyaml==6.0.4' --with 'websockets==15.0.1' \
    python -m pytest -p no:cacheprovider -x -v -rxXs tests/e2e/test_studio_live.py ${PYTEST_ARGS:-}
echo "e2e: passed in $(( $(date +%s) - started ))s" >&2
