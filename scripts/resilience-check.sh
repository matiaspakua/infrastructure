#!/usr/bin/env bash
# Restart the API and PostgreSQL, and prove a logical backup restores.
# Prints measured timings. Does not drop the application database.
# The dump is piped into the restore: no dump file is written.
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
DUMP_VOLUME="/var/lib/postgresql/data/notaire-backup.dump"
LOCK_NAME="${PGCONTAINER}-resilience-lock"
COPY_NAME="${PGCONTAINER}-resilience-copy"
APP_NAME="notaire-resilience-check"

WORKDIR=""
HOLDING_LOCK=0
LOCK_PID=""
COPY_PID=""
COPY_STARTING=0
RESTART_PID=""
CLEANED=0
ASKED_COPIES=0
RESULT="FAIL"
ERROR=""
INTERRUPT_CODE=""
PRINTED=0
DUMP_BYTES=""
SOURCE_FLYWAY=""
RESTORED_FLYWAY=""
BACKEND_RECOVERY=""
POSTGRES_RECOVERY=""
IMAGE=""

say() {
    printf '%s\n' "$1" || true
}

say_err() {
    printf '%s\n' "$1" >&2 || true
}

fail() {
    ERROR="$1"
    RESULT="FAIL"
    exit 1
}

run_wait() {
    local pid status
    set -m
    "$@" 9>&- >"${WORKDIR}/cmd.out" 2>>"${WORKDIR}/cmd.err" &
    pid=$!
    set +m
    wait "$pid"
    status=$?
    cat "${WORKDIR}/cmd.out"
    return "$status"
}

require_container() {
    docker inspect "$1" >/dev/null 2>&1 || fail "container $1 is not present"
}

wait_health() {
    local limit="$1"
    local i out
    for i in $(seq 1 "$limit"); do
        if out="$(run_wait curl -sf "$HEALTH_URL")" && printf '%s' "$out" | grep -q '"status":"UP"'; then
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
        if run_wait docker exec "$PGCONTAINER" pg_isready -U "$PGUSER" -d "$PGDB" >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    return 1
}

psql_at() {
    run_wait docker exec "$PGCONTAINER" psql -U "$PGUSER" -d "$1" -tAc "$2"
}

valid_restore_name() {
    printf '%s' "$RESTORE_DB" | grep -Eq '^[a-z_][a-z0-9_]{0,62}$' || return 1
    [ "$RESTORE_DB" != "$PGDB" ] || return 1
    [ "$RESTORE_DB" != "postgres" ] || return 1
    [ "$RESTORE_DB" != "template0" ] || return 1
    [ "$RESTORE_DB" != "template1" ] || return 1
    return 0
}

lock_status() {
    docker inspect -f '{{.State.Status}}' "$LOCK_NAME" 2>/dev/null || true
}

start_lock_client() {
    local fifo="$WORKDIR/lock.fifo"
    rm -f "$fifo"
    mkfifo "$fifo"
    # Open read-write first so the later read redirect does not block.
    exec 9<>"$fifo"
    set -m
    docker run -i --rm --pull never --network none --name "$LOCK_NAME" \
        "$IMAGE" cat <"$fifo" >/dev/null 2>"$WORKDIR/lock.err" 9>&- &
    LOCK_PID=$!
    set +m
}

wait_lock_running() {
    local i status
    for i in $(seq 1 50); do
        if [ -n "$LOCK_PID" ] && ! kill -0 "$LOCK_PID" 2>/dev/null; then
            wait "$LOCK_PID" || true
            LOCK_PID=""
            return 1
        fi
        status="$(lock_status)"
        # The name can already be running because another check holds it.
        # This run owns the lock only while its own client is still alive.
        if [ "$status" = "running" ] && [ -n "$LOCK_PID" ] && kill -0 "$LOCK_PID" 2>/dev/null; then
            sleep 0.15
            if [ -n "$LOCK_PID" ] && kill -0 "$LOCK_PID" 2>/dev/null && [ "$(lock_status)" = "running" ]; then
                return 0
            fi
            wait "$LOCK_PID" 2>/dev/null || true
            LOCK_PID=""
            return 1
        fi
        sleep 0.1
    done
    return 1
}

clear_stale_lock() {
    local status i
    status="$(lock_status)"
    if [ "$status" = "created" ]; then
        for i in $(seq 1 50); do
            status="$(lock_status)"
            [ "$status" = "created" ] || break
            sleep 0.1
        done
    fi
    status="$(lock_status)"
    case "$status" in
        running)
            return 1
            ;;
        created|exited|dead)
            docker rm "$LOCK_NAME" >/dev/null 2>&1 || true
            return 0
            ;;
        "")
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

lock_is_running() {
    docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$LOCK_NAME"
}

take_lock() {
    local attempt err
    IMAGE="$(docker inspect -f '{{.Image}}' "$PGCONTAINER")"
    [ -n "$IMAGE" ] || fail "could not read the database image"
    if lock_is_running; then
        fail "another check is already running (lock $LOCK_NAME)"
    fi
    for attempt in 1 2; do
        start_lock_client
        if wait_lock_running; then
            HOLDING_LOCK=1
            return 0
        fi
        exec 9>&- || true
        err="$(cat "$WORKDIR/lock.err" 2>/dev/null || true)"
        if printf '%s' "$err" | grep -qi 'already in use\|Conflict'; then
            if [ "$(lock_status)" = "running" ]; then
                fail "another check is already running (lock $LOCK_NAME)"
            fi
            if [ "$attempt" -eq 1 ] && clear_stale_lock; then
                continue
            fi
            if [ "$(lock_status)" = "running" ]; then
                fail "another check is already running (lock $LOCK_NAME)"
            fi
        fi
        fail "could not take the check lock: ${err:-docker run failed}"
    done
    fail "another check is already running (lock $LOCK_NAME)"
}

release_lock() {
    # Close the pipe whenever it is open, including before HOLDING_LOCK=1.
    # Otherwise cat keeps the lock container and wait never returns.
    exec 9>&- || true
    HOLDING_LOCK=0
    if [ -n "$LOCK_PID" ]; then
        wait "$LOCK_PID" 2>/dev/null || true
        LOCK_PID=""
    fi
}

copy_container_present() {
    docker inspect "$COPY_NAME" >/dev/null 2>&1
}

stop_copy_container() {
    local i
    for i in $(seq 1 50); do
        if copy_container_present; then
            docker rm -f "$COPY_NAME" >/dev/null 2>&1 || true
        fi
        if [ -z "$COPY_PID" ] || ! kill -0 "$COPY_PID" 2>/dev/null; then
            break
        fi
        sleep 0.1
    done
    if [ -n "$COPY_PID" ]; then
        wait "$COPY_PID" 2>/dev/null || true
        COPY_PID=""
    fi
    if copy_container_present; then
        docker rm -f "$COPY_NAME" >/dev/null 2>&1 || true
    fi
}

terminate_copy_sessions() {
    local i left
    for i in $(seq 1 5); do
        if ! psql_at postgres "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = '${APP_NAME}';" >/dev/null 2>&1; then
            return 1
        fi
        left="$(psql_at postgres "SELECT count(*) FROM pg_stat_activity WHERE application_name = '${APP_NAME}';" 2>/dev/null || true)"
        left="$(printf '%s' "$left" | tr -d '[:space:]')"
        if [ "$left" = "0" ]; then
            return 0
        fi
        sleep 1
    done
    return 1
}

drop_test_database() {
    if [ "$RESTORE_DB" = "$PGDB" ] || [ "$RESTORE_DB" = "postgres" ] || [ "$RESTORE_DB" = "template0" ] || [ "$RESTORE_DB" = "template1" ]; then
        return 1
    fi
    psql_at postgres "DROP DATABASE IF EXISTS \"${RESTORE_DB}\" WITH (FORCE);" >/dev/null
}

delete_old_dumps() {
    local status=0
    docker exec "$PGCONTAINER" rm -f "$DUMP_VOLUME" >/dev/null 2>&1 || status=1
    docker exec "$PGCONTAINER" sh -c 'cd /tmp && rm -f notaire-backup.dump' >/dev/null 2>&1 || status=1
    return "$status"
}

database_listed() {
    local names status
    set +e
    names="$(psql_at postgres "SELECT datname FROM pg_database;" 2>/dev/null)"
    status=$?
    set -e
    if [ "$status" -ne 0 ]; then
        return 2
    fi
    printf '%s\n' "$names" | grep -qx "$RESTORE_DB"
}

asked_file() {
    local out status
    set +e
    out="$(docker exec "$PGCONTAINER" sh -c "$1" 2>/dev/null)"
    status=$?
    set -e
    if [ "$status" -ne 0 ]; then
        printf 'unanswered'
        return
    fi
    printf '%s' "$out" | tr -d '[:space:]'
}

look_for_copies() {
    local remain="" db_status=0 volume_answer="" tmp_answer=""
    if copy_container_present; then
        remain="${remain} copy container ${COPY_NAME}"
    fi
    if ! wait_postgres 5; then
        remain="${remain} unconfirmed database ${RESTORE_DB}"
        printf '%s' "$remain"
        return 1
    fi
    database_listed || db_status=$?
    if [ "$db_status" -eq 0 ]; then
        remain="${remain} database ${RESTORE_DB}"
    elif [ "$db_status" -eq 2 ]; then
        remain="${remain} unconfirmed database ${RESTORE_DB}"
    fi
    volume_answer="$(asked_file 'if [ -e /var/lib/postgresql/data/notaire-backup.dump ]; then echo present; else echo absent; fi')"
    if [ "$volume_answer" = "present" ]; then
        remain="${remain} dump ${DUMP_VOLUME}"
    elif [ "$volume_answer" != "absent" ]; then
        remain="${remain} unconfirmed dump ${DUMP_VOLUME}"
    fi
    tmp_answer="$(asked_file 'cd /tmp && if [ -e notaire-backup.dump ]; then echo present; else echo absent; fi')"
    if [ "$tmp_answer" = "present" ]; then
        remain="${remain} dump notaire-backup.dump"
    elif [ "$tmp_answer" != "absent" ]; then
        remain="${remain} unconfirmed dump notaire-backup.dump"
    fi
    printf '%s' "$remain"
    [ -z "$remain" ]
}

print_manual_removal() {
    say_err "a copy remains:${REMAINING}"
    say_err "remove it by hand:"
    say_err "docker rm -f ${COPY_NAME}"
    say_err "docker exec ${PGCONTAINER} psql -U ${PGUSER} -d postgres -c \"DROP DATABASE IF EXISTS \\\"${RESTORE_DB}\\\" WITH (FORCE);\""
    say_err "docker exec ${PGCONTAINER} rm -f ${DUMP_VOLUME}"
    say_err "docker exec ${PGCONTAINER} sh -c 'cd /tmp && rm -f notaire-backup.dump'"
}

remove_copies() {
    local failed=0
    ASKED_COPIES=1
    CLEANED=0
    stop_copy_container
    terminate_copy_sessions || true
    drop_test_database >/dev/null 2>&1 || failed=1
    delete_old_dumps || failed=1
    REMAINING="$(look_for_copies || true)"
    if [ -n "$REMAINING" ] || [ "$failed" -ne 0 ]; then
        if [ -z "$REMAINING" ]; then
            REMAINING=" database ${RESTORE_DB} dump notaire-backup.dump copy container ${COPY_NAME}"
        fi
        return 1
    fi
    CLEANED=1
    return 0
}

copy_inner_script() {
    cat <<'EOF'
set +e
psql -w -U "$PGUSER" -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$RESTORE_DB\";"
if [ $? -ne 0 ]; then
    echo "CREATE DATABASE failed" >&2
    exit 1
fi
set -o pipefail
rm -f "$HOME/dump_bytes" "$HOME/dump_counted"
pg_dump -w -U "$PGUSER" -d "$PGDB" -Fc \
    | tee >(wc -c | tr -d "[:space:]" > "$HOME/dump_bytes"; printf '1' > "$HOME/dump_counted") \
    | pg_restore -w -U "$PGUSER" -d "$RESTORE_DB" --no-owner --exit-on-error
dump_st=${PIPESTATUS[0]}
rest_st=${PIPESTATUS[2]}
counted=0
while [ ! -f "$HOME/dump_counted" ]; do
    counted=$((counted + 1))
    if [ "$counted" -gt 50 ]; then
        break
    fi
    sleep 0.1
done
if [ -f "$HOME/dump_bytes" ]; then
    echo "dump_bytes=$(cat "$HOME/dump_bytes")"
fi
if [ "$rest_st" -ne 0 ]; then
    echo "pg_restore failed" >&2
    exit 1
fi
if [ "$dump_st" -ne 0 ] && [ "$dump_st" -ne 141 ]; then
    echo "pg_dump failed" >&2
    exit 1
fi
exit 0
EOF
}

run_copy() {
    local status
    # A leftover cleanup left CLEANED=1. Mark the copy unfinished before the
    # client starts, and keep an interrupt from exiting until COPY_PID is known.
    CLEANED=0
    COPY_STARTING=1
    set -m
    docker run --pull never \
        --network "container:${PGCONTAINER}" \
        --name "$COPY_NAME" \
        --user postgres \
        --cap-drop ALL \
        --security-opt no-new-privileges \
        --tmpfs /var/lib/postgresql/data \
        -e PGUSER="$PGUSER" \
        -e PGDB="$PGDB" \
        -e RESTORE_DB="$RESTORE_DB" \
        -e PGHOST=127.0.0.1 \
        -e PGAPPNAME="$APP_NAME" \
        "$IMAGE" \
        bash -c "$(copy_inner_script)" \
        >"$WORKDIR/copy.out" 2>"$WORKDIR/copy.err" 9>&- &
    COPY_PID=$!
    set +m
    COPY_STARTING=0
    if [ -n "$INTERRUPT_CODE" ]; then
        exit "$INTERRUPT_CODE"
    fi
    wait "$COPY_PID"
    status=$?
    COPY_PID=""
    if [ -f "$WORKDIR/copy.out" ]; then
        DUMP_BYTES="$(grep -E '^dump_bytes=[0-9]+$' "$WORKDIR/copy.out" | tail -1 | cut -d= -f2- || true)"
    fi
    if [ "$status" -ne 0 ]; then
        if [ -f "$WORKDIR/copy.err" ]; then
            cat "$WORKDIR/copy.err" >&2 || true
        fi
        return "$status"
    fi
    return 0
}

restart_container() {
    local status
    set -m
    docker restart "$1" >/dev/null 2>"${WORKDIR}/restart.err" 9>&- &
    RESTART_PID=$!
    set +m
    wait "$RESTART_PID"
    status=$?
    RESTART_PID=""
    return "$status"
}

on_interrupt() {
    local code="$1"
    INTERRUPT_CODE="$code"
    RESULT="FAIL"
    ERROR="interrupted"
    # The copy client may already be running while COPY_PID is still empty.
    # Leave now and the exit path cannot wait for that client.
    if [ "$COPY_STARTING" = 1 ]; then
        return 0
    fi
    exit "$code"
}

on_exit() {
    local code=$?
    trap '' INT TERM HUP PIPE
    trap - EXIT
    set +e
    if [ -n "$RESTART_PID" ]; then
        wait "$RESTART_PID" 2>/dev/null || true
        RESTART_PID=""
    fi
    if [ "$HOLDING_LOCK" = 1 ] && [ "$ASKED_COPIES" = 1 ] && [ "$CLEANED" != 1 ]; then
        if ! remove_copies; then
            RESULT="FAIL"
            if [ -z "$ERROR" ]; then
                ERROR="a copy remains"
            fi
            print_manual_removal
            code=1
        fi
    fi
    release_lock
    if [ -n "$WORKDIR" ]; then
        rm -rf "$WORKDIR"
    fi
    if [ -n "$INTERRUPT_CODE" ]; then
        RESULT="FAIL"
        code="$INTERRUPT_CODE"
    fi
    if [ "$RESULT" = "PASS" ] && [ "$code" -eq 0 ] && [ -z "$INTERRUPT_CODE" ]; then
        say "resilience_result=PASS"
        say "dump_bytes=${DUMP_BYTES}"
        say "flyway_success_source=${SOURCE_FLYWAY}"
        say "flyway_success_restored=${RESTORED_FLYWAY}"
        say "backend_restart_recovery_seconds=${BACKEND_RECOVERY}"
        say "postgres_restart_recovery_seconds=${POSTGRES_RECOVERY}"
        exit 0
    fi
    say "resilience_result=FAIL"
    if [ -n "$ERROR" ]; then
        say_err "resilience_error=$ERROR"
    fi
    if [ "$code" -eq 0 ]; then
        code=1
    fi
    exit "$code"
}

if ! valid_restore_name; then
    say "resilience_result=FAIL"
    say_err "resilience_error=refusing test database name ${RESTORE_DB}"
    exit 1
fi

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/notaire-resilience.XXXXXX")"
trap 'on_interrupt 130' INT
trap 'on_interrupt 143' TERM
trap 'on_interrupt 129' HUP
trap 'on_exit' EXIT

require_container "$PGCONTAINER"
require_container "$APICONTAINER"
take_lock
wait_health 30 || fail "API was not UP before the checks"
wait_postgres 30 || fail "PostgreSQL was not ready before the checks"

remove_copies || fail "could not remove a leftover copy"

if ! run_copy; then
    fail "the copy or restore failed"
fi

SOURCE_FLYWAY="$(psql_at "$PGDB" "SELECT count(*) FROM flyway_schema_history WHERE success;")" \
    || fail "could not read flyway history of the application database"
RESTORED_FLYWAY="$(psql_at "$RESTORE_DB" "SELECT count(*) FROM flyway_schema_history WHERE success;")" \
    || fail "could not read flyway history of the test database"
SOURCE_FLYWAY="$(echo "$SOURCE_FLYWAY" | tr -d '[:space:]')"
RESTORED_FLYWAY="$(echo "$RESTORED_FLYWAY" | tr -d '[:space:]')"

remove_copies || fail "could not remove the test copy"

if [ "$SOURCE_FLYWAY" != "$RESTORED_FLYWAY" ] || [ -z "$SOURCE_FLYWAY" ] || [ "$SOURCE_FLYWAY" = "0" ]; then
    fail "flyway history mismatch source=${SOURCE_FLYWAY} restored=${RESTORED_FLYWAY}"
fi
if [ -z "$DUMP_BYTES" ]; then
    fail "dump size was not counted"
fi

start="$(date +%s)"
restart_container "$APICONTAINER" || fail "API restart failed"
wait_health 120 || fail "API did not return UP after restart"
BACKEND_RECOVERY="$(( $(date +%s) - start ))"

start="$(date +%s)"
restart_container "$PGCONTAINER" || fail "PostgreSQL restart failed"
wait_postgres 120 || fail "PostgreSQL did not accept connections after restart"
wait_health 120 || fail "API did not return UP after the database restart"
POSTGRES_RECOVERY="$(( $(date +%s) - start ))"

RESULT="PASS"
exit 0
