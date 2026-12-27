#!/usr/bin/env python3
"""Docker tests of the backup check. One command, never a silent skip.

REQUIRE_DOCKER=1 python3 tests/resilience_docker.py

Without Docker each test is NOT RUN. That is never a pass. With REQUIRE_DOCKER=1
a missing Docker daemon is a failure.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _layout import INFRA

SCRIPT = INFRA / "scripts" / "resilience-check.sh"
IMAGE = "postgres:16.15"
RESTORE_DB = "notaire_restore_check"
APP_DB = "notaire"
SEED_ROWS = 250_000
TESTS = (
    "test_docker_success_leaves_no_copy",
    "test_docker_failed_restore_leaves_no_copy",
    "test_docker_failed_step_leaves_no_copy_and_says_fail",
    "test_docker_interrupted_leaves_no_copy",
    "test_docker_interrupted_while_taking_the_lock",
    "test_docker_no_dump_file_in_lasting_storage",
    "test_docker_check_after_a_forced_kill",
    "test_docker_dump_left_by_infra_v1_1_1_is_removed",
    "test_docker_second_check_stops_and_first_finishes",
    "test_docker_application_database_is_never_touched",
    "test_docker_result_lines_are_the_same",
    "test_docker_no_new_volume_remains",
)


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"status":"UP"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


def docker_ok() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def run(cmd: list[str], timeout: float = 60, check: bool = True, env: dict | None = None):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    if check and result.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{result.stdout}{result.stderr}")
    return result


def default_signals() -> None:
    # A caller that ignores a signal hands that down, and bash cannot trap a
    # signal it was started ignoring: the check would never hear the interruption.
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_DFL)


class Lab:
    def __init__(self, tmpfs: str | None = None, seed_rows: int = SEED_ROWS):
        token = f"{os.getpid()}-{int(time.time() * 1000) % 1_000_000}"
        self.pg = f"nota20-pg-{token}"
        self.api = f"nota20-api-{token}"
        self.volume = f"nota20-vol-{token}"
        self.tmpfs = tmpfs
        self.seed_rows = seed_rows
        self.health = None
        self.httpd = None
        self.port = None
        self.env_file = None
        self.pg_user = "admin"
        self.work = Path(tempfile.mkdtemp(prefix="nota20-docker-"))
        self._restart_marks: dict[str, str] = {}

    def start(self) -> None:
        pg_cmd = [
            "docker",
            "run",
            "-d",
            "--name",
            self.pg,
            "-e",
            "POSTGRES_USER=admin",
            "-e",
            "POSTGRES_PASSWORD=admin",
            "-e",
            "POSTGRES_DB=notaire",
        ]
        if self.tmpfs:
            pg_cmd.extend(["--tmpfs", f"/var/lib/postgresql/data:rw,size={self.tmpfs}"])
        else:
            run(["docker", "volume", "create", self.volume])
            pg_cmd.extend(["-v", f"{self.volume}:/var/lib/postgresql/data"])
        pg_cmd.append(IMAGE)
        run(pg_cmd, timeout=120)
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                self.api,
                "--entrypoint",
                "sleep",
                IMAGE,
                "3600",
            ],
            timeout=120,
        )
        self._wait_pg()
        self._seed()
        self.httpd = HTTPServer(("127.0.0.1", 0), Health)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.env_file = self.work / "env"
        self.write_env("admin")
        self.mark_restarts()

    def write_env(self, user: str) -> None:
        self.pg_user = user
        self.env_file.write_text(
            f"POSTGRES_USER={user}\nPOSTGRES_DB=notaire\n", encoding="utf-8"
        )

    def _wait_pg(self) -> None:
        for _ in range(60):
            ready = run(
                ["docker", "exec", self.pg, "pg_isready", "-h", "127.0.0.1", "-U", "admin", "-d", "notaire"],
                check=False,
            )
            if ready.returncode == 0:
                return
            time.sleep(0.5)
        raise RuntimeError("throwaway PostgreSQL did not become ready")

    def psql(self, db: str, sql: str, user: str = "admin") -> str:
        result = run(
            ["docker", "exec", self.pg, "psql", "-U", user, "-d", db, "-tAc", sql]
        )
        return result.stdout.strip()

    def _seed(self) -> None:
        self.psql(
            "notaire",
            "CREATE TABLE flyway_schema_history (installed_rank int, success boolean);"
            "INSERT INTO flyway_schema_history VALUES (1, true), (2, true), (3, true);",
        )
        self.psql(
            "notaire",
            "CREATE TABLE people (id int, name text, payload text);"
            f"INSERT INTO people SELECT g, 'n' || g, repeat('office-row-', 12) "
            f"FROM generate_series(1, {self.seed_rows}) AS g;",
        )
        self.psql(
            "notaire",
            "CREATE TABLE deeds (id int, title text);"
            "INSERT INTO deeds VALUES (1, 'sale'), (2, 'will');",
        )
        self.psql(
            "notaire",
            "CREATE TABLE payments (id int, amount int);"
            "INSERT INTO payments VALUES (1, 10), (2, 20);",
        )
        self.psql(
            "notaire",
            "CREATE TABLE audit_trail (id int, event text);"
            "INSERT INTO audit_trail VALUES (1, 'open'), (2, 'sign');",
        )

    def env(self, extra: dict | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["INFRA_ENV_FILE"] = str(self.env_file)
        env["NOTAIRE_POSTGRES_CONTAINER_NAME"] = self.pg
        env["NOTAIRE_BACKEND_CONTAINER_NAME"] = self.api
        env["BACKEND_HEALTH_URL"] = f"http://127.0.0.1:{self.port}/actuator/health"
        env["TMPDIR"] = str(self.work)
        if extra:
            env.update(extra)
        return env

    def check(self, extra: dict | None = None, timeout: float = 120):
        return subprocess.run(
            ["bash", str(SCRIPT)],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=self.env(extra),
        )

    def start_check(self, extra: dict | None = None) -> subprocess.Popen:
        return subprocess.Popen(
            ["bash", str(SCRIPT)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self.env(extra),
            start_new_session=True,
            preexec_fn=default_signals,
        )

    def dump_in_volume(self) -> bool:
        listed = run(
            ["docker", "exec", self.pg, "sh", "-c", "ls -1 /var/lib/postgresql/data"],
            check=False,
        )
        return "notaire-backup.dump" in listed.stdout

    def dump_in_tmp(self) -> bool:
        listed = run(
            ["docker", "exec", self.pg, "sh", "-c", "ls -1 /tmp"],
            check=False,
        )
        return "notaire-backup.dump" in listed.stdout

    def databases(self) -> list[str]:
        raw = self.psql("postgres", "SELECT datname FROM pg_database ORDER BY 1;")
        return [line for line in raw.splitlines() if line]

    def restore_db_present(self) -> bool:
        return RESTORE_DB in self.databases()

    def helpers(self) -> list[str]:
        listed = run(["docker", "ps", "-a", "--format", "{{.Names}}"], check=False)
        names = []
        for line in listed.stdout.splitlines():
            if line.startswith(self.pg) and line != self.pg:
                names.append(line)
        return names

    def copy_container_running(self) -> bool:
        return any(name.endswith("-resilience-copy") for name in self.helpers())

    def copy_container_id(self) -> str:
        result = run(
            ["docker", "inspect", "-f", "{{.Id}}", f"{self.pg}-resilience-copy"],
            check=False,
        )
        if result.returncode != 0:
            return ""
        return result.stdout.strip()

    def lock_running(self) -> bool:
        listed = run(["docker", "ps", "--format", "{{.Names}}"], check=False)
        return f"{self.pg}-resilience-lock" in listed.stdout.splitlines()

    def dump_or_restore_running(self) -> bool:
        listed = run(
            [
                "docker",
                "exec",
                self.pg,
                "sh",
                "-c",
                "ps -eo args | grep -E 'pg_dump|pg_restore' | grep -v grep || true",
            ],
            check=False,
        )
        return bool(listed.stdout.strip())

    def copying(self) -> bool:
        return (
            self.dump_in_volume()
            or self.copy_container_running()
            or self.dump_or_restore_running()
        )

    def mark_restarts(self) -> None:
        self._restart_marks = {
            name: self._stamp(name) for name in (self.pg, self.api)
        }

    def _stamp(self, name: str) -> str:
        result = run(
            [
                "docker",
                "inspect",
                "-f",
                "{{.State.StartedAt}} {{.RestartCount}} {{.State.Restarting}} {{.State.Status}}",
                name,
            ],
            check=False,
        )
        return result.stdout.strip()

    def restart_begun(self) -> bool:
        for name in (self.pg, self.api):
            stamp = self._stamp(name)
            if " true " in f" {stamp} " or stamp.endswith(" restarting"):
                return True
            if self._restart_marks.get(name) and stamp != self._restart_marks[name]:
                return True
        return False

    def tables(self) -> list[str]:
        raw = self.psql(
            APP_DB,
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1;",
        )
        return [line for line in raw.splitlines() if line]

    def app_checksum(self) -> str:
        parts = []
        for table in self.tables():
            ident = '"' + table.replace('"', '""') + '"'
            count = self.psql(APP_DB, f"SELECT count(*) FROM {ident};")
            digest = self.psql(
                APP_DB,
                "SELECT md5(COALESCE(string_agg(row_hash, '' ORDER BY row_hash), '')) "
                f"FROM (SELECT md5(CAST(t AS text)) AS row_hash FROM {ident} t) s;",
            )
            parts.append(f"{table}:{count}:{digest}")
        return hashlib.sha256("|".join(parts).encode()).hexdigest()

    def fill_disk(self) -> None:
        run(
            [
                "docker",
                "exec",
                self.pg,
                "sh",
                "-c",
                "dd if=/dev/zero of=/var/lib/postgresql/data/nota20-fill bs=1024 "
                ">/dev/null 2>&1 || true",
            ],
            check=False,
            timeout=60,
        )

    def free_disk(self) -> None:
        run(
            [
                "docker",
                "exec",
                self.pg,
                "rm",
                "-f",
                "/var/lib/postgresql/data/nota20-fill",
            ],
            check=False,
        )

    def refuse_create(self) -> None:
        self.psql("postgres", "DROP ROLE IF EXISTS nota20_noddl;")
        self.psql("postgres", "CREATE ROLE nota20_noddl LOGIN;")
        self.psql("postgres", "GRANT pg_read_all_data TO nota20_noddl;")
        self.psql("notaire", "GRANT CONNECT ON DATABASE notaire TO nota20_noddl;")
        self.write_env("nota20_noddl")

    def allow_create(self) -> None:
        self.write_env("admin")
        run(
            ["docker", "exec", self.pg, "psql", "-U", "admin", "-d", "postgres", "-c",
             "DROP ROLE IF EXISTS nota20_noddl;"],
            check=False,
        )

    def repair(self) -> None:
        run(["docker", "start", self.pg], check=False)
        run(["docker", "start", self.api], check=False)
        try:
            self._wait_pg()
        except RuntimeError:
            return
        self.free_disk()
        self.allow_create()
        names = []
        try:
            names = self.databases()
        except RuntimeError:
            return
        if APP_DB not in names:
            run(
                [
                    "docker",
                    "exec",
                    self.pg,
                    "psql",
                    "-U",
                    "admin",
                    "-d",
                    "postgres",
                    "-c",
                    "CREATE DATABASE notaire;",
                ],
                check=False,
            )
            self._seed()
        hidden = "flyway_schema_history_hidden"
        try:
            tables = self.tables()
        except RuntimeError:
            tables = []
        if hidden in tables and "flyway_schema_history" not in tables:
            self.psql(
                APP_DB,
                "ALTER TABLE flyway_schema_history_hidden RENAME TO flyway_schema_history;",
            )
        if RESTORE_DB in names:
            run(
                [
                    "docker",
                    "exec",
                    self.pg,
                    "psql",
                    "-U",
                    "admin",
                    "-d",
                    "postgres",
                    "-c",
                    f'DROP DATABASE IF EXISTS "{RESTORE_DB}" WITH (FORCE);',
                ],
                check=False,
            )
        run(
            [
                "docker",
                "exec",
                self.pg,
                "psql",
                "-U",
                "admin",
                "-d",
                "template1",
                "-c",
                "DROP TABLE IF EXISTS people;",
            ],
            check=False,
        )
        run(
            [
                "docker",
                "exec",
                self.pg,
                "rm",
                "-f",
                "/var/lib/postgresql/data/notaire-backup.dump",
            ],
            check=False,
        )
        run(
            ["docker", "exec", self.pg, "sh", "-c", "cd /tmp && rm -f notaire-backup.dump"],
            check=False,
        )
        for name in self.helpers():
            run(["docker", "rm", "-f", "-v", name], check=False)
        self.mark_restarts()

    def close(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
        for name in (self.pg, self.api, *self.helpers()):
            run(["docker", "rm", "-f", "-v", name], check=False)
        if not self.tmpfs:
            run(["docker", "volume", "rm", "-f", self.volume], check=False)
        shutil.rmtree(self.work, True)


def result_of(stdout: str) -> str | None:
    for line in stdout.splitlines():
        if line.startswith("resilience_result="):
            return line.split("=", 1)[1]
    return None


def no_copy(lab: Lab) -> None:
    if lab.dump_in_volume() or lab.dump_in_tmp():
        raise AssertionError("a dump file remains")
    if lab.restore_db_present():
        raise AssertionError("the test database remains")
    leftover = [name for name in lab.helpers() if name.endswith("-resilience-copy")]
    if leftover:
        raise AssertionError(f"copy container remains: {leftover}")


def wait_until(lab: Lab, pred, proc: subprocess.Popen | None, timeout: float, what: str) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if pred():
                return
        except RuntimeError:
            pass
        if proc is not None and proc.poll() is not None:
            break
        time.sleep(0.05)
    raise AssertionError(f"never saw {what}")


def finish_check(proc: subprocess.Popen, timeout: float = 90) -> tuple[int, str, str]:
    out, err = proc.communicate(timeout=timeout)
    return proc.returncode, out or "", err or ""


def interrupt_when(lab: Lab, pred, what: str, sig: int = signal.SIGINT) -> tuple[int, str, str]:
    lab.mark_restarts()
    proc = lab.start_check()
    try:
        wait_until(lab, pred, proc, 40, what)
    except AssertionError:
        if proc.poll() is None:
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        raise
    os.kill(proc.pid, sig)
    code, out, err = finish_check(proc, timeout=40)
    time.sleep(0.6)
    return code, out, err


def test_docker_success_leaves_no_copy(lab: Lab) -> None:
    before = lab.app_checksum()
    result = lab.check()
    if result.returncode != 0 or result_of(result.stdout) != "PASS":
        raise AssertionError(result.stdout + result.stderr)
    no_copy(lab)
    if lab.app_checksum() != before:
        raise AssertionError("the application's records changed")


def test_docker_failed_restore_leaves_no_copy(lab: Lab) -> None:
    lab.psql("template1", "CREATE TABLE people (id int, name text, payload text);")
    try:
        result = lab.check()
        if result_of(result.stdout) != "FAIL":
            raise AssertionError(result.stdout + result.stderr)
        no_copy(lab)
    finally:
        lab.psql("template1", "DROP TABLE IF EXISTS people;")


def test_docker_failed_step_leaves_no_copy_and_says_fail(lab: Lab) -> None:
    lab.psql("notaire", "ALTER TABLE flyway_schema_history RENAME TO flyway_schema_history_hidden;")
    try:
        result = lab.check()
        if result_of(result.stdout) != "FAIL":
            raise AssertionError("missing history table: no FAIL line\n" + result.stdout + result.stderr)
        no_copy(lab)
    finally:
        lab.repair()

    lab.refuse_create()
    try:
        result = lab.check()
        if result_of(result.stdout) != "FAIL":
            raise AssertionError("create refused: no FAIL line\n" + result.stdout + result.stderr)
        no_copy(lab)
    finally:
        lab.repair()

    small = Lab(tmpfs="96m", seed_rows=2000)
    try:
        small.start()
        small.fill_disk()
        result = small.check()
        if result_of(result.stdout) != "FAIL":
            raise AssertionError("full disk: no FAIL line\n" + result.stdout + result.stderr)
        small.free_disk()
        no_copy(small)
    finally:
        small.close()


def test_docker_interrupted_leaves_no_copy(lab: Lab) -> None:
    cases = (
        (lab.restore_db_present, "creating the test database"),
        (lab.copying, "copying"),
        (
            lambda: lab.restore_db_present()
            and not lab.copying()
            and not lab.restart_begun(),
            "counting",
        ),
        (lab.restart_begun, "restarting"),
    )
    for pred, what in cases:
        lab.repair()
        code, out, err = interrupt_when(lab, pred, what)
        if result_of(out) == "PASS":
            raise AssertionError(f"interrupted while {what} said PASS\n{out}{err}")
        if code == 0:
            raise AssertionError(f"interrupted while {what} exited 0\n{out}{err}")
        no_copy(lab)


def test_docker_interrupted_while_taking_the_lock(lab: Lab) -> None:
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        lab.repair()
        proc = lab.start_check()
        try:
            wait_until(lab, lab.lock_running, proc, 20, f"the lock container before signal {sig}")
        except AssertionError:
            if proc.poll() is None:
                os.kill(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)
            raise
        os.kill(proc.pid, sig)
        try:
            code, out, err = finish_check(proc, timeout=20)
        except subprocess.TimeoutExpired:
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
            raise AssertionError(f"interrupted while taking the lock with {sig} hung")
        if result_of(out) == "PASS":
            raise AssertionError(f"interrupted while taking the lock said PASS\n{out}{err}")
        if code == 0:
            raise AssertionError(f"interrupted while taking the lock exited 0\n{out}{err}")
        if lab.lock_running():
            raise AssertionError("the lock container remained after the interruption")
        no_copy(lab)
        again = lab.check()
        if again.returncode != 0 or result_of(again.stdout) != "PASS":
            raise AssertionError(
                "a later check was refused after an interruption while taking the lock\n"
                + again.stdout
                + again.stderr
            )


def test_docker_no_dump_file_in_lasting_storage(lab: Lab) -> None:
    lab.mark_restarts()
    proc = lab.start_check()
    seen_copy = False
    seen_dump = False
    deadline = time.time() + 40
    while proc.poll() is None and time.time() < deadline:
        if lab.copying():
            seen_copy = True
        if lab.dump_in_volume():
            seen_dump = True
            break
        time.sleep(0.05)
    finish_check(proc, timeout=90)
    if not seen_copy and not seen_dump:
        raise AssertionError("never saw the copy, so lasting storage was not inspected in time")
    if seen_dump:
        raise AssertionError("lasting storage held the dump during the check")


def test_docker_check_after_a_forced_kill(lab: Lab) -> None:
    lab.mark_restarts()
    proc = lab.start_check()
    wait_until(lab, lab.copying, proc, 40, "copying before SIGKILL")
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)
    time.sleep(0.5)
    leftover_db = lab.restore_db_present()
    leftover_dump = lab.dump_in_volume()
    old_copy = lab.copy_container_id()
    lab.mark_restarts()
    nxt = lab.start_check()

    def next_copy_started() -> bool:
        current = lab.copy_container_id()
        return bool(current) and current != old_copy

    if leftover_db or leftover_dump or old_copy:
        wait_until(
            lab,
            lambda: (not leftover_db or not lab.restore_db_present())
            and (not leftover_dump or not lab.dump_in_volume())
            or next_copy_started(),
            nxt,
            40,
            "the next check to start after SIGKILL",
        )
        if next_copy_started() and (
            (leftover_db and lab.restore_db_present())
            or (leftover_dump and lab.dump_in_volume())
            or (old_copy and lab.copy_container_id() == old_copy)
        ):
            if nxt.poll() is None:
                os.kill(nxt.pid, signal.SIGKILL)
                nxt.wait(timeout=10)
            raise AssertionError("the next check copied before it removed what SIGKILL left")
    code, out, err = finish_check(nxt, timeout=120)
    if code != 0 or result_of(out) != "PASS":
        raise AssertionError(out + err)
    no_copy(lab)

    lab.repair()
    lab.mark_restarts()
    proc = lab.start_check()
    wait_until(lab, lab.copying, proc, 40, "copying before the power cut")
    run(["docker", "kill", lab.pg], check=False)
    if proc.poll() is None:
        try:
            finish_check(proc, timeout=20)
        except subprocess.TimeoutExpired:
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
    run(["docker", "start", lab.pg])
    lab._wait_pg()
    result = lab.check()
    if result.returncode != 0 or result_of(result.stdout) != "PASS":
        raise AssertionError("after the power cut the next check did not run\n" + result.stdout + result.stderr)
    no_copy(lab)


def test_docker_dump_left_by_infra_v1_1_1_is_removed(lab: Lab) -> None:
    run(
        [
            "docker",
            "exec",
            lab.pg,
            "sh",
            "-c",
            "echo leftover > /var/lib/postgresql/data/notaire-backup.dump",
        ]
    )
    result = lab.check()
    if lab.dump_in_volume():
        raise AssertionError("the dump left by infra-v1.1.1 is still in lasting storage")
    if result_of(result.stdout) not in {"PASS", "FAIL"}:
        raise AssertionError(result.stdout + result.stderr)


def _second_during(lab: Lab, pred, what: str) -> None:
    lab.repair()
    lab.mark_restarts()
    first = lab.start_check()
    wait_until(lab, pred, first, 40, what)
    second = lab.check(timeout=40)
    code, out, err = finish_check(first, timeout=120)
    if result_of(second.stdout) == "PASS":
        raise AssertionError(f"the second check ran to PASS while {what}")
    text = second.stdout + second.stderr
    if not any(word in text.lower() for word in ("another check", "in progress", "already running", "lock")):
        raise AssertionError(f"the second check gave no clear message while {what}:\n{text}")
    if code != 0 or result_of(out) != "PASS":
        raise AssertionError(f"the first check did not finish while {what}\n{out}{err}")
    no_copy(lab)


def test_docker_second_check_stops_and_first_finishes(lab: Lab) -> None:
    _second_during(lab, lab.copying, "copying")
    _second_during(lab, lab.restart_begun, "restarting")


def test_docker_application_database_is_never_touched(lab: Lab) -> None:
    before = lab.app_checksum()
    counts = {table: lab.psql(APP_DB, f'SELECT count(*) FROM "{table}";') for table in lab.tables()}
    lab.check()
    if lab.app_checksum() != before:
        raise AssertionError("the application's records changed")
    if APP_DB not in lab.databases():
        raise AssertionError("the application's database is gone")
    after = {table: lab.psql(APP_DB, f'SELECT count(*) FROM "{table}";') for table in lab.tables()}
    if after != counts:
        raise AssertionError(f"row counts changed: {counts} -> {after}")
    refused = lab.check(extra={"RESTORE_DB": APP_DB})
    if APP_DB not in lab.databases():
        raise AssertionError("RESTORE_DB=notaire dropped the application's database")
    if lab.app_checksum() != before:
        raise AssertionError("RESTORE_DB=notaire changed the application's records")
    if result_of(refused.stdout) == "PASS" or refused.returncode == 0:
        raise AssertionError("the application's database was accepted as the test database")


def test_docker_result_lines_are_the_same(lab: Lab) -> None:
    result = lab.check()
    names = [
        "resilience_result",
        "dump_bytes",
        "flyway_success_source",
        "flyway_success_restored",
        "backend_restart_recovery_seconds",
        "postgres_restart_recovery_seconds",
    ]
    lines = [line for line in result.stdout.splitlines() if line]
    if result.returncode != 0 or len(lines) != 6:
        raise AssertionError(result.stdout + result.stderr)
    for name, line in zip(names, lines):
        if not line.startswith(name + "="):
            raise AssertionError(result.stdout)
    printed = int(lines[1].split("=", 1)[1])
    if printed <= 0:
        raise AssertionError("dump_bytes is empty")
    run(
        [
            "docker",
            "exec",
            lab.pg,
            "pg_dump",
            "-U",
            "admin",
            "-d",
            "notaire",
            "-Fc",
            "-f",
            "/tmp/nota20-compare.dump",
        ]
    )
    size = run(["docker", "exec", lab.pg, "stat", "-c%s", "/tmp/nota20-compare.dump"])
    run(["docker", "exec", lab.pg, "sh", "-c", "cd /tmp && rm -f nota20-compare.dump"], check=False)
    if printed != int(size.stdout.strip()):
        raise AssertionError(f"dump_bytes={printed} file={size.stdout.strip()}")


def test_docker_no_new_volume_remains(lab: Lab) -> None:
    before = set(run(["docker", "volume", "ls", "-q"]).stdout.split())
    lab.check()
    after = set(run(["docker", "volume", "ls", "-q"]).stdout.split())
    extra = after - before
    if extra:
        raise AssertionError(f"new volumes remain: {sorted(extra)}")


HANDLERS = {
    "test_docker_success_leaves_no_copy": test_docker_success_leaves_no_copy,
    "test_docker_failed_restore_leaves_no_copy": test_docker_failed_restore_leaves_no_copy,
    "test_docker_failed_step_leaves_no_copy_and_says_fail": test_docker_failed_step_leaves_no_copy_and_says_fail,
    "test_docker_interrupted_leaves_no_copy": test_docker_interrupted_leaves_no_copy,
    "test_docker_interrupted_while_taking_the_lock": test_docker_interrupted_while_taking_the_lock,
    "test_docker_no_dump_file_in_lasting_storage": test_docker_no_dump_file_in_lasting_storage,
    "test_docker_check_after_a_forced_kill": test_docker_check_after_a_forced_kill,
    "test_docker_dump_left_by_infra_v1_1_1_is_removed": test_docker_dump_left_by_infra_v1_1_1_is_removed,
    "test_docker_second_check_stops_and_first_finishes": test_docker_second_check_stops_and_first_finishes,
    "test_docker_application_database_is_never_touched": test_docker_application_database_is_never_touched,
    "test_docker_result_lines_are_the_same": test_docker_result_lines_are_the_same,
    "test_docker_no_new_volume_remains": test_docker_no_new_volume_remains,
}


def report_not_run() -> int:
    for name in TESTS:
        print(f"{name} NOT RUN")
    skipped = len(TESTS)
    print(f"resilience_docker ran=0 passed=0 skipped={skipped} failed=0")
    if os.environ.get("REQUIRE_DOCKER") == "1":
        return 1
    return 0


def main() -> int:
    if not docker_ok():
        return report_not_run()
    ran = passed = failed = 0
    lab = Lab()
    try:
        lab.start()
        for name in TESTS:
            ran += 1
            try:
                HANDLERS[name](lab)
            except Exception as exc:
                failed += 1
                print(f"{name} FAILED: {exc}")
            else:
                passed += 1
                print(f"{name} PASSED")
            try:
                lab.repair()
            except Exception as exc:
                print(f"{name} REPAIR: {exc}")
    except Exception as exc:
        print(f"setup FAILED: {exc}")
        failed += 1
        ran = max(ran, 1)
    finally:
        lab.close()
    skipped = 0
    print(f"resilience_docker ran={ran} passed={passed} skipped={skipped} failed={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
