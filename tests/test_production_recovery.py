#!/usr/bin/env python3
"""Follow the incident runbook on a throwaway production compose project (#2612).

The commands come from the runbook, so the page and the test cannot differ.
A clone of this repository alone skips by name. In Notaire's CI a missing
Docker is a failure.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from _layout import INFRA

RUNBOOK = INFRA / "docs" / "INCIDENT-RUNBOOK.md"
NGINX = "nginx:1.27.5-alpine"
HEALTH_ONCE = "curl -fsS http://localhost/actuator/health"
STANDIN = """server {
    listen 8080;
    listen [::]:8080;
    location = /actuator/health {
        default_type application/json;
        return 200 '{"status":"UP"}';
    }
    location = /actuator/health/liveness {
        default_type application/json;
        return 200 '{"status":"UP"}';
    }
}
server {
    listen 3000;
    listen [::]:3000;
    location = / {
        return 200 'ok';
    }
}
"""


def in_ci() -> bool:
    return os.environ.get("CI", "").lower() in ("1", "true", "yes") or bool(os.environ.get("GITHUB_ACTIONS"))


def notaire_root() -> Path | None:
    parent = INFRA.parent
    if (parent / "docker-compose.prod.yml").is_file():
        return parent
    sibling = parent / "notaire"
    if (sibling / "docker-compose.prod.yml").is_file():
        return sibling
    return None


def docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def commands_in(section: str) -> list[str]:
    found = re.findall(r"`([^`]+)`", section)
    return [item for item in found if item.startswith(("curl ", "docker ", "bash "))]


class ProductionRecoveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = notaire_root()
        if cls.app is None:
            raise unittest.SkipTest("Notaire is not beside this repository")
        if not docker_ok():
            if in_ci():
                raise AssertionError("Docker is required in CI; a skip is never a pass")
            raise unittest.SkipTest("Docker is not available")

    def setUp(self):
        self.token = f"n2r{os.getpid()}{int(time.time()) % 10000}"
        self.project = f"nota2r{self.token}"
        self.root = Path(tempfile.mkdtemp(prefix="nota2-rec-"))
        self.port = free_port()
        self.addCleanup(self._cleanup)
        self._write_stack()
        self._up()

    def _env(self) -> dict:
        env = os.environ.copy()
        env["COMPOSE_PROJECT_NAME"] = self.project
        return env

    def _replace_once(self, text: str, old: str, new: str) -> str:
        found = text.count(old)
        if found != 1:
            self.fail(f"expected one {old!r} in docker-compose.prod.yml, found {found}")
        return text.replace(old, new, 1)

    def _nginx_instead_of_build(self, text: str, pattern: str) -> str:
        rewritten, count = re.subn(pattern, f"    image: {NGINX}\n", text, count=1)
        if count != 1:
            self.fail("docker-compose.prod.yml has no backend or frontend build to replace")
        return rewritten

    def _mount_standin(self, text: str, container: str) -> str:
        old = f"    image: {NGINX}\n    container_name: {container}\n"
        new = (
            f"    image: {NGINX}\n"
            "    volumes:\n"
            "      - ./nginx-standin.conf:/etc/nginx/conf.d/default.conf:ro\n"
            f"    container_name: {container}\n"
        )
        return self._replace_once(text, old, new)

    def _write_stack(self) -> None:
        """A changed copy of the real production file.

        Services, volumes and the marker stay. Only container names, the
        published port, and the backend and frontend images change. The
        stand-ins mount a small Nginx config so the real health checks pass.
        """
        source = (self.app / "docker-compose.prod.yml").read_text(encoding="utf-8")
        rewritten = source
        rewritten = self._replace_once(
            rewritten, "container_name: notary-postgres", f"container_name: {self.project}-postgres"
        )
        rewritten = self._replace_once(
            rewritten, "container_name: notary-backend", f"container_name: {self.project}-backend"
        )
        rewritten = self._replace_once(
            rewritten, "container_name: notaire-frontend", f"container_name: {self.project}-frontend"
        )
        rewritten = self._replace_once(
            rewritten, "container_name: notary-reverse-proxy", f"container_name: {self.project}-proxy"
        )
        rewritten = self._replace_once(rewritten, '"80:80"', f'"{self.port}:80"')
        rewritten = self._nginx_instead_of_build(
            rewritten,
            r"    build:\n      context: \.\n      dockerfile: backend-api/Dockerfile\n    image: ghcr\.io/matiaspakua/notaire/backend:\S+[^\n]*\n",
        )
        rewritten = self._nginx_instead_of_build(
            rewritten,
            r"    build:\n      context: \./frontend\n      dockerfile: Dockerfile\n    image: ghcr\.io/matiaspakua/notaire/frontend:\S+[^\n]*\n",
        )
        rewritten = self._mount_standin(rewritten, f"{self.project}-backend")
        rewritten = self._mount_standin(rewritten, f"{self.project}-frontend")
        for service in ("\n  postgres:\n", "\n  backend:\n", "\n  frontend:\n", "\n  reverse-proxy:\n"):
            self.assertIn(service, rewritten)
        self.assertIn("\n  postgres_data:\n", rewritten)
        if "production_marker" in source:
            self.assertIn("production_marker", rewritten)
        self.assertNotIn("ghcr.io/matiaspakua/notaire/backend", rewritten)
        self.assertNotIn("ghcr.io/matiaspakua/notaire/frontend", rewritten)
        self.assertIn("./nginx-standin.conf:/etc/nginx/conf.d/default.conf:ro", rewritten)
        (self.root / "nginx-standin.conf").write_text(STANDIN, encoding="utf-8")
        (self.root / "docker-compose.prod.yml").write_text(rewritten, encoding="utf-8")
        nginx_rel = Path("infra/deploy/kustomize/base/nginx.conf")
        nginx_src = self.app / nginx_rel
        if not nginx_src.is_file():
            self.fail(f"the production proxy config is missing: {nginx_rel}")
        dest = self.root / nginx_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(nginx_src, dest)
        (self.root / ".env").write_text(
            "\n".join(
                [
                    "POSTGRES_DB=notaire",
                    "POSTGRES_USER=admin",
                    "POSTGRES_PASSWORD=admin",
                    "POSTGRES_EXPORTER_USER=exporter",
                    "POSTGRES_EXPORTER_PASSWORD=exporter",
                    "JWT_SECRET=nota2-test-jwt-secret-of-at-least-32-bytes",
                    "ACTUATOR_USER=notaire-metrics",
                    "ACTUATOR_PASSWORD=nota2-actuator-password",
                    "APP_ADMIN_USER=admin",
                    "APP_ADMIN_PASSWORD=admin",
                    "NOTAIRE_MFA_ENCRYPTION_KEY=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
                    "",
                ]
            ),
            encoding="utf-8",
        )

    def compose(self, *args: str, timeout: int = 180) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "compose", "-f", "docker-compose.prod.yml", "--env-file", ".env", *args],
            cwd=self.root,
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def _health(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["curl", "-fsS", f"http://localhost:{self.port}/actuator/health"],
            capture_output=True,
            text=True,
            timeout=20,
        )

    def _up(self) -> None:
        result = self.compose("up", "-d", "--wait", "--wait-timeout", "180", timeout=300)
        self.assertEqual(0, result.returncode, result.stderr)
        health = self._health()
        self.assertEqual(0, health.returncode, health.stderr)
        self.assertIn("UP", health.stdout)

    def _cleanup(self) -> None:
        try:
            self.compose("down", "--volumes", "--remove-orphans", timeout=120)
        except subprocess.TimeoutExpired:
            pass
        shutil.rmtree(self.root, ignore_errors=True)

    def psql(self, sql: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                "docker",
                "exec",
                "-e",
                "PGPASSWORD=admin",
                f"{self.project}-postgres",
                "psql",
                "-U",
                "admin",
                "-d",
                "notaire",
                "-tAc",
                sql,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )

    def run_runbook_commands(self, heading: str, first_must_fail: bool = False) -> str:
        text = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn(heading, text)
        body = text.split(heading, 1)[1]
        nxt = re.search(r"\n### |\n## ", body)
        section = body[: nxt.start()] if nxt else body
        commands = commands_in(section)
        self.assertTrue(commands, heading)
        output = []
        expected_first = HEALTH_ONCE.replace(
            "http://localhost/actuator/health",
            f"http://localhost:{self.port}/actuator/health",
        )
        for index, command in enumerate(commands):
            rewritten = command.replace("notary-postgres", f"{self.project}-postgres")
            rewritten = rewritten.replace("notary-backend", f"{self.project}-backend")
            rewritten = rewritten.replace("localhost/actuator/health", f"localhost:{self.port}/actuator/health")
            rewritten = rewritten.replace("http://localhost/", f"http://localhost:{self.port}/")
            try:
                result = subprocess.run(
                    rewritten,
                    cwd=self.root,
                    shell=True,
                    capture_output=True,
                    text=True,
                    env=self._env(),
                    timeout=300,
                )
            except subprocess.TimeoutExpired:
                self.fail(f"command did not finish within 300s: {rewritten}")
            output.append(result.stdout + result.stderr)
            detail = rewritten + "\n" + result.stdout + result.stderr
            if first_must_fail and index == 0:
                self.assertEqual(expected_first, rewritten, detail)
                self.assertEqual(
                    22,
                    result.returncode,
                    "the first health check must fail while the backend is stopped\n" + detail,
                )
            else:
                self.assertEqual(0, result.returncode, detail)
        return "\n".join(output)

    def test_postgres_recovery_keeps_the_row_and_health_goes_through_the_proxy(self):
        written = self.psql("CREATE TABLE nota2_keep(id int); INSERT INTO nota2_keep VALUES (9);")
        self.assertEqual(0, written.returncode, written.stderr)
        stopped = subprocess.run(
            ["docker", "stop", f"{self.project}-postgres"], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(0, stopped.returncode, stopped.stderr)
        self.run_runbook_commands("Postgres is not accepting connections")
        read = self.psql("SELECT id FROM nota2_keep;")
        self.assertEqual("9", read.stdout.strip(), read.stdout + read.stderr)
        health = self._health()
        self.assertEqual(0, health.returncode, health.stderr)
        self.assertIn("UP", health.stdout)

    def test_unhealthy_backend_recovery_needs_no_unpublished_port_or_start_script(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        section = text.split("Application health is not OK", 1)[1].split("###", 1)[0]
        self.assertNotIn("localhost:8080", section)
        self.assertNotIn("workspace/stack/start.sh", section)
        subprocess.run(
            ["docker", "stop", f"{self.project}-backend"], check=True, capture_output=True, timeout=30
        )
        self.run_runbook_commands("Application health is not OK", first_must_fail=True)
        health = self._health()
        self.assertEqual(0, health.returncode, health.stderr)


if __name__ == "__main__":
    unittest.main()
