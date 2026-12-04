#!/usr/bin/env bash
# Verifies this infrastructure product (standalone or as a git submodule).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [ -z "${NOTAIRE_APP_ROOT:-}" ] && [ -f "$(dirname "$ROOT")/ops/system.yaml" ]; then
    export NOTAIRE_APP_ROOT="$(cd "$(dirname "$ROOT")" && pwd)"
fi

python3 -m unittest discover -s tests -t tests -p 'test_*.py'
