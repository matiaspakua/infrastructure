#!/usr/bin/env bash
# Restart the API and PostgreSQL, and prove a logical backup restores.
# Prints measured timings. Does not drop the application database.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$SCRIPT_DIR/common.sh"

ENV_FILE="$(resolve_env_file)"
read_env_key() {
    local key="$1"
    local fallback="$2"
    local value
    value="$(grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '\r' || true)"
    if [ -n "$value" ]; then
        printf '%s' "$value"
    else
        printf '%s' "$fallback"
    fi
}

PGUSER="$(read_env_key POSTGRES_USER admin)"
PGDB="$(read_env_key POSTGRES_DB notaire)"
PGCONTAINER="${NOTAIRE_POSTGRES_CONTAINER_NAME:-notary-postgres}"
APICONTAINER="${NOTAIRE_BACKEND_CONTAINER_NAME:-notary-backend}"
HEALTH_URL="${BACKEND_HEALTH_URL:-http://127.0.0.1:8080/actuator/health}"
RESTORE_DB="${RESTORE_DB:-notaire_restore_check}"
WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/notaire-resilience.XXXXXX")"
trap 'rm -rf "$WORKDIR"' EXIT
# Dump stays inside the Postgres container; the restore log stays in TMPDIR.
DUMP_PATH="/var/lib/postgresql/data/notaire-backup.dump"
RESTORE_LOG="$WORKDIR/notaire-pg-restore.log"

fail() {
    echo "resilience_result=FAIL"
    echo "resilience_error=$1" >&2
    exit 1
}

require_container() {
    docker inspect "$1" >/dev/null 2>&1 || fail "container $1 is not present"
}

wait_health() {
    local limit="$1"
    local i
    for i in $(seq 1 "$limit"); do
        if curl -sf "$HEALTH_URL" | grep -q '"status":"UP"'; then
            return 0
        fi
        sleep 1
    done
    return 1
}

wait_postgres() {
    local limit="$1"
    local i
    for i in $(seq 1 "$limit"); do
        if docker exec "$PGCONTAINER" pg_isready -U "$PGUSER" -d "$PGDB" >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    return 1
}

psql_at() {
    docker exec "$PGCONTAINER" psql -U "$PGUSER" -d "$1" -tAc "$2"
}

require_container "$PGCONTAINER"
require_container "$APICONTAINER"
wait_health 30 || fail "API was not UP before the checks"
wait_postgres 30 || fail "PostgreSQL was not ready before the checks"

docker exec "$PGCONTAINER" pg_dump -U "$PGUSER" -d "$PGDB" -Fc -f "$DUMP_PATH"
DUMP_BYTES="$(docker exec "$PGCONTAINER" stat -c%s "$DUMP_PATH")"

docker exec "$PGCONTAINER" psql -U "$PGUSER" -d postgres -c \
    "DROP DATABASE IF EXISTS ${RESTORE_DB};" >/dev/null
docker exec "$PGCONTAINER" psql -U "$PGUSER" -d postgres -c \
    "CREATE DATABASE ${RESTORE_DB};" >/dev/null
if ! docker exec "$PGCONTAINER" pg_restore -U "$PGUSER" -d "$RESTORE_DB" \
    --no-owner --exit-on-error "$DUMP_PATH" >"$RESTORE_LOG" 2>&1; then
    cat "$RESTORE_LOG" >&2
    docker exec "$PGCONTAINER" psql -U "$PGUSER" -d postgres -c \
        "DROP DATABASE IF EXISTS ${RESTORE_DB};" >/dev/null || true
    fail "pg_restore exited non-zero"
fi

SOURCE_FLYWAY="$(psql_at "$PGDB" "SELECT count(*) FROM flyway_schema_history WHERE success;")"
RESTORED_FLYWAY="$(psql_at "$RESTORE_DB" "SELECT count(*) FROM flyway_schema_history WHERE success;")"
SOURCE_FLYWAY="$(echo "$SOURCE_FLYWAY" | tr -d '[:space:]')"
RESTORED_FLYWAY="$(echo "$RESTORED_FLYWAY" | tr -d '[:space:]')"
docker exec "$PGCONTAINER" psql -U "$PGUSER" -d postgres -c \
    "DROP DATABASE IF EXISTS ${RESTORE_DB};" >/dev/null
docker exec "$PGCONTAINER" rm -f "$DUMP_PATH"

if [ "$SOURCE_FLYWAY" != "$RESTORED_FLYWAY" ] || [ -z "$SOURCE_FLYWAY" ] || [ "$SOURCE_FLYWAY" = "0" ]; then
    fail "flyway history mismatch source=${SOURCE_FLYWAY} restored=${RESTORED_FLYWAY}"
fi

start="$(date +%s)"
docker restart "$APICONTAINER" >/dev/null
wait_health 120 || fail "API did not return UP after restart"
BACKEND_RECOVERY="$(( $(date +%s) - start ))"

start="$(date +%s)"
docker restart "$PGCONTAINER" >/dev/null
wait_postgres 120 || fail "PostgreSQL did not accept connections after restart"
wait_health 120 || fail "API did not return UP after the database restart"
POSTGRES_RECOVERY="$(( $(date +%s) - start ))"

echo "resilience_result=PASS"
echo "dump_bytes=${DUMP_BYTES}"
echo "flyway_success_source=${SOURCE_FLYWAY}"
echo "flyway_success_restored=${RESTORED_FLYWAY}"
echo "backend_restart_recovery_seconds=${BACKEND_RECOVERY}"
echo "postgres_restart_recovery_seconds=${POSTGRES_RECOVERY}"
