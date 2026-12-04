#!/bin/bash
# Shared path and env resolution for the infra scripts. Source it, do not run it.
#
# Everything is resolved from infra/ itself. The only optional couplings to the
# application are the declared application root and system descriptor.

INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OBSERVABILITY_COMPOSE="$INFRA_DIR/observability/docker-compose.yml"
if [ -n "${NOTAIRE_APP_ROOT:-}" ]; then
    NOTAIRE_APP_ROOT="$(cd "$NOTAIRE_APP_ROOT" && pwd)"
elif [ -f "$(dirname "$INFRA_DIR")/ops/system.yaml" ]; then
    NOTAIRE_APP_ROOT="$(cd "$(dirname "$INFRA_DIR")" && pwd)"
else
    unset NOTAIRE_APP_ROOT
fi
export NOTAIRE_APP_ROOT

# System descriptor: explicit path, adopter ops/system.yaml, or product fixture.
if [ -z "${SYSTEM_DESCRIPTOR:-}" ]; then
    if [ -n "${NOTAIRE_APP_ROOT:-}" ] && [ -f "$NOTAIRE_APP_ROOT/ops/system.yaml" ]; then
        SYSTEM_DESCRIPTOR="$NOTAIRE_APP_ROOT/ops/system.yaml"
    else
        SYSTEM_DESCRIPTOR="$INFRA_DIR/systems/fixtures/example.yaml"
    fi
fi
export SYSTEM_DESCRIPTOR

# Render APP_NETWORK / SYSTEM_ID from the descriptor when PyYAML is available.
if command -v python3 >/dev/null 2>&1; then
    if python3 -c "import yaml" 2>/dev/null; then
        python3 "$INFRA_DIR/scripts/render-system.py" >/dev/null
    fi
fi
if [ -f "$INFRA_DIR/observability/generated/system.env" ]; then
    # shellcheck disable=SC1091
    set -a
    . "$INFRA_DIR/observability/generated/system.env"
    set +a
fi
APP_NETWORK="${NOTAIRE_APP_NETWORK:-${APP_NETWORK:-notaire_notary-network}}"
export APP_NETWORK

if [ -n "${NOTAIRE_APP_ROOT:-}" ]; then
    SECURITY_REPORTS_DIR="${SECURITY_REPORTS_DIR:-$NOTAIRE_APP_ROOT/reports/security}"
else
    SECURITY_REPORTS_DIR="${SECURITY_REPORTS_DIR:-$INFRA_DIR/observability/generated/security-reports}"
fi
export SECURITY_REPORTS_DIR

# Env file precedence: INFRA_ENV_FILE, then infra/.env.
resolve_env_file() {
    if [ -n "${INFRA_ENV_FILE:-}" ]; then
        echo "$INFRA_ENV_FILE"
    elif [ -f "$INFRA_DIR/.env" ]; then
        echo "$INFRA_DIR/.env"
    else
        echo "$INFRA_DIR/.env"
    fi
}
