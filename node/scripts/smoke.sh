#!/usr/bin/env bash
# Bridge smoke test. Runs the Python pytest suite and the Node bridge test.
# No API keys required.
#
# Usage:
#   bash node/scripts/smoke.sh
#
# Resolves `tgmd` in this order:
#   1. $TGMD_ENTRY if exported
#   2. $REPO/.venv/bin/tgmd if it exists
#   3. `tgmd` on PATH

set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"

if [[ -z "${TGMD_ENTRY:-}" ]]; then
  if [[ -x "$REPO/.venv/bin/tgmd" ]]; then
    export TGMD_ENTRY="$REPO/.venv/bin/tgmd"
  fi
fi

echo "==> python tests"
if [[ -x "$REPO/.venv/bin/pytest" ]]; then
  "$REPO/.venv/bin/pytest" tests/ -q
else
  pytest tests/ -q
fi

echo
echo "==> node bridge test (TGMD_ENTRY=${TGMD_ENTRY:-<unset, using PATH>})"
node "$REPO/node/test-bridge.js"
