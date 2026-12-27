#!/usr/bin/env python3
"""Docker tests of the backup check. One command, never a silent skip.

REQUIRE_DOCKER=1 python3 tests/resilience_docker.py

Without Docker each test is NOT RUN. That is never a pass. With REQUIRE_DOCKER=1
a missing Docker daemon is a failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _layout import INFRA

SCRIPT = INFRA / "scripts" / "resilience-check.sh"
IMAGE = "postgres:16.15"
TESTS = (
    "test_docker_success_leaves_no_copy",
    "test_docker_failed_restore_leaves_no_copy",
    "test_docker_failed_step_leaves_no_copy_and_says_fail",
    "test_docker_interrupted_leaves_no_copy",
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


class Lab:
    def __init__(self):
        token = f"{os.getpid()}-{int(time.time())}"
        self.pg = f"nota20-pg-{token}"
        self.api = f"nota20-api-{token}"
        self.volume = f"nota20-vol-{token}"
        self.health = None
        self.httpd = None
        self.port = None
        self.env_file = None
        self.work = Path(tempfile.mkdtemp(prefix="nota20-docker-"))

    def start(self) -> None:
        run(["docker", "volume", "create", self.volume])
        run(
            [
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
                "-v",
                f"{self.volume}:/var/lib/postgresql/data",
                IMAGE,
            ],
            timeout=120,
        )
        run(["docker", "run", "-d", "--name", self.api, "alpine:3.20", "sleep", "3600"], timeout=120)
        self._wait_pg()
        self._seed()
        self.httpd = HTTPServer(("127.0.0.1", 0), Health)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.env_file = self.work / "env"
        self.env_file.write_text("POSTGRES_USER=admin\nPOSTGRES_DB=notaire\n", encoding="utf-8")

    def _wait_pg(self) -> None:
        for _ in range(40):
            ready = run(
                ["docker", "exec", self.pg, "pg_isready", "-U", "admin", "-d", "notaire"],
                check=False,
            )
            if ready.returncode == 0:
                return
            time.sleep(0.5)
        raise RuntimeError("throwaway PostgreSQL did not become ready")

    def psql(self, db: str, sql: str) -> str:
        result = run(
            ["docker", "exec", self.pg, "psql", "-U", "admin", "-d", db, "-tAc", sql]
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
            "CREATE TABLE people (id int, name text);"
            "INSERT INTO people VALUES (1, 'Ada'), (2, 'Lin');",
        )

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["INFRA_ENV_FILE"] = str(self.env_file)
        env["NOTAIRE_POSTGRES_CONTAINER_NAME"] = self.pg
        env["NOTAIRE_BACKEND_CONTAINER_NAME"] = self.api
        env["BACKEND_HEALTH_URL"] = f"http://127.0.0.1:{self.port}/actuator/health"
        env["TMPDIR"] = str(self.work)
        return env

    def check(self, extra: dict | None = None, timeout: float = 90):
        env = self.env()
        if extra:
            env.update(extra)
        return subprocess.run(
            ["bash", str(SCRIPT)],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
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
        return "notaire_restore_check" in self.databases()

    def app_checksum(self) -> str:
        people = self.psql("notaire", "SELECT count(*) FROM people;")
        flyway = self.psql("notaire", "SELECT count(*) FROM flyway_schema_history WHERE success;")
        payload = self.psql("notaire", "SELECT id, name FROM people ORDER BY id;")
        return hashlib.sha256(f"{people}|{flyway}|{payload}".encode()).hexdigest()

    def helpers(self) -> list[str]:
        listed = run(["docker", "ps", "-a", "--format", "{{.Names}}"], check=False)
        names = []
        for line in listed.stdout.splitlines():
            if line.startswith(self.pg) and line != self.pg:
                names.append(line)
        return names

    def close(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
        for name in (self.pg, self.api, *self.helpers()):
            run(["docker", "rm", "-f", name], check=False)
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


def test_docker_success_leaves_no_copy(lab: Lab) -> None:
    before = lab.app_checksum()
    result = lab.check()
    if result.returncode != 0 or result_of(result.stdout) != "PASS":
        raise AssertionError(result.stdout + result.stderr)
    no_copy(lab)
    if lab.app_checksum() != before:
        raise AssertionError("the application's records changed")


def test_docker_failed_restore_leaves_no_copy(lab: Lab) -> None:
    lab.psql("template1", "CREATE TABLE already_there (id int);")
    try:
        result = lab.check()
        if result_of(result.stdout) != "FAIL":
            raise AssertionError(result.stdout + result.stderr)
        no_copy(lab)
    finally:
        lab.psql("template1", "DROP TABLE IF EXISTS already_there;")


def test_docker_failed_step_leaves_no_copy_and_says_fail(lab: Lab) -> None:
    lab.psql("notaire", "ALTER TABLE flyway_schema_history RENAME TO flyway_schema_history_hidden;")
    try:
        result = lab.check()
        if result_of(result.stdout) != "FAIL":
            raise AssertionError("missing history table: no FAIL line\n" + result.stdout + result.stderr)
        no_copy(lab)
    finally:
        lab.psql("notaire", "ALTER TABLE flyway_schema_history_hidden RENAME TO flyway_schema_history;")


def test_docker_interrupted_leaves_no_copy(lab: Lab) -> None:
    proc = subprocess.Popen(
        ["bash", str(SCRIPT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=lab.env(),
        start_new_session=True,
    )
    time.sleep(0.4)
    os.killpg(proc.pid, signal.SIGINT)
    out, err = proc.communicate(timeout=30)
    if result_of(out) == "PASS":
        raise AssertionError("interrupted check said PASS")
    time.sleep(0.5)
    no_copy(lab)


def test_docker_no_dump_file_in_lasting_storage(lab: Lab) -> None:
    proc = subprocess.Popen(
        ["bash", str(SCRIPT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=lab.env(),
        start_new_session=True,
    )
    seen = False
    deadline = time.time() + 20
    while proc.poll() is None and time.time() < deadline:
        if lab.dump_in_volume():
            seen = True
            break
        time.sleep(0.05)
    proc.communicate(timeout=60)
    if seen:
        raise AssertionError("lasting storage held the dump during the check")


def test_docker_check_after_a_forced_kill(lab: Lab) -> None:
    proc = subprocess.Popen(
        ["bash", str(SCRIPT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=lab.env(),
        start_new_session=True,
    )
    time.sleep(0.4)
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)
    time.sleep(0.5)
    result = lab.check()
    if result.returncode != 0 or result_of(result.stdout) != "PASS":
        raise AssertionError(result.stdout + result.stderr)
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


def test_docker_second_check_stops_and_first_finishes(lab: Lab) -> None:
    first = subprocess.Popen(
        ["bash", str(SCRIPT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=lab.env(),
        start_new_session=True,
    )
    time.sleep(0.3)
    second = lab.check(timeout=30)
    out, err = first.communicate(timeout=90)
    if result_of(second.stdout) == "PASS":
        raise AssertionError("the second check ran to PASS")
    if result_of(out) != "PASS":
        raise AssertionError("the first check did not finish\n" + out + err)
    no_copy(lab)


def test_docker_application_database_is_never_touched(lab: Lab) -> None:
    before = lab.app_checksum()
    lab.check()
    if lab.app_checksum() != before:
        raise AssertionError("the application's records changed")
    if "notaire" not in lab.databases():
        raise AssertionError("the application's database is gone")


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
    dump = run(
        ["docker", "exec", lab.pg, "pg_dump", "-U", "admin", "-d", "notaire", "-Fc"]
    )
    # dump_bytes must equal a file dump of the same data; the current script
    # writes that file, the new one counts the pipe.
    printed = int(lines[1].split("=", 1)[1])
    if printed <= 0:
        raise AssertionError("dump_bytes is empty")
    file_dump = lab.work / "compare.dump"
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
    run(["docker", "exec", lab.pg, "rm", "-f", "/tmp/nota20-compare.dump"], check=False)
    if printed != int(size.stdout.strip()):
        raise AssertionError(f"dump_bytes={printed} file={size.stdout.strip()}")
    del dump, file_dump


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
    # Allow running from the repository root or from tests/.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
