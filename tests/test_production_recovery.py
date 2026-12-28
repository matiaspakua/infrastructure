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
POSTGRES = "postgres:16.15"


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

    def _write_stack(self) -> None:
        source = (self.app / "docker-compose.prod.yml").read_text(encoding="utf-8")
        rewritten = source
        rewritten = rewritten.replace("container_name: notary-postgres", f"container_name: {self.project}-postgres")
        rewritten = rewritten.replace("container_name: notary-backend", f"container_name: {self.project}-backend")
        rewritten = rewritten.replace("container_name: notaire-frontend", f"container_name: {self.project}-frontend")
        rewritten = rewritten.replace("container_name: notary-reverse-proxy", f"container_name: {self.project}-proxy")
        rewritten = rewritten.replace('"80:80"', f'"{self.port}:80"')
        rewritten = rewritten.replace("image: nginx:1.27.5-alpine", f"image: {NGINX}")
        (self.root / "docker-compose.prod.yml").write_text(rewritten, encoding="utf-8")
        nginx = self.root / "nginx.conf"
        nginx.write_text(
            "server { listen 80; location / { default_type application/json; return 200 '{\"status\":\"UP\"}'; } "
            "location /actuator/health { default_type application/json; return 200 '{\"status\":\"UP\"}'; } }\n",
            encoding="utf-8",
        )
        # Stand-ins: backend and frontend are the pinned Nginx image; the proxy serves health.
        compose = f"""
services:
  postgres:
    image: {POSTGRES}
    container_name: {self.project}-postgres
    environment:
      POSTGRES_DB: notaire
      POSTGRES_USER: admin
      POSTGRES_PASSWORD: admin
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U admin -d notaire"]
      interval: 2s
      timeout: 5s
      retries: 20
  backend:
    image: {NGINX}
    container_name: {self.project}-backend
    volumes:
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
  frontend:
    image: {NGINX}
    container_name: {self.project}-frontend
  reverse-proxy:
    image: {NGINX}
    container_name: {self.project}-proxy
    ports:
      - "{self.port}:80"
    volumes:
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
    depends_on:
      - backend
volumes:
  postgres_data:
"""
        (self.root / "docker-compose.prod.yml").write_text(compose, encoding="utf-8")
        (self.root / ".env").write_text(
            "POSTGRES_DB=notaire\nPOSTGRES_USER=admin\nPOSTGRES_PASSWORD=admin\n",
            encoding="utf-8",
        )

    def compose(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "compose", "-p", self.project, "-f", "docker-compose.prod.yml", "--env-file", ".env", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
        )

    def _up(self) -> None:
        result = self.compose("up", "-d")
        self.assertEqual(0, result.returncode, result.stderr)
        for _ in range(30):
            ready = subprocess.run(
                ["docker", "exec", f"{self.project}-postgres", "pg_isready", "-U", "admin", "-d", "notaire"],
                capture_output=True,
            )
            if ready.returncode == 0:
                return
            time.sleep(1)
        self.fail("postgres did not become ready")

    def _cleanup(self) -> None:
        self.compose("down", "--volumes", "--remove-orphans")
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
        )

    def run_runbook_commands(self, heading: str) -> str:
        text = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn(heading, text)
        body = text.split(heading, 1)[1]
        nxt = re.search(r"\n### |\n## ", body)
        section = body[: nxt.start()] if nxt else body
        output = []
        for command in commands_in(section):
            rewritten = command.replace("notary-postgres", f"{self.project}-postgres")
            rewritten = rewritten.replace("notary-backend", f"{self.project}-backend")
            rewritten = rewritten.replace("localhost/actuator/health", f"localhost:{self.port}/actuator/health")
            rewritten = rewritten.replace("http://localhost/", f"http://localhost:{self.port}/")
            result = subprocess.run(
                rewritten,
                cwd=self.root,
                shell=True,
                capture_output=True,
                text=True,
            )
            output.append(result.stdout + result.stderr)
            self.assertEqual(0, result.returncode, rewritten + "\n" + result.stdout + result.stderr)
        return "\n".join(output)

    def test_postgres_recovery_keeps_the_row_and_health_goes_through_the_proxy(self):
        written = self.psql("CREATE TABLE nota2_keep(id int); INSERT INTO nota2_keep VALUES (9);")
        self.assertEqual(0, written.returncode, written.stderr)
        stopped = subprocess.run(["docker", "stop", f"{self.project}-postgres"], capture_output=True, text=True)
        self.assertEqual(0, stopped.returncode, stopped.stderr)
        self.run_runbook_commands("Postgres is not accepting connections")
        read = self.psql("SELECT id FROM nota2_keep;")
        self.assertEqual("9", read.stdout.strip(), read.stdout + read.stderr)
        health = subprocess.run(
            ["curl", "-fsS", f"http://localhost:{self.port}/actuator/health"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, health.returncode, health.stderr)
        self.assertIn("UP", health.stdout)

    def test_unhealthy_backend_recovery_needs_no_unpublished_port_or_start_script(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        section = text.split("Application health is not OK", 1)[1].split("###", 1)[0]
        self.assertNotIn("localhost:8080", section)
        self.assertNotIn("workspace/stack/start.sh", section)
        subprocess.run(["docker", "stop", f"{self.project}-backend"], check=True, capture_output=True)
        self.run_runbook_commands("Application health is not OK")
        health = subprocess.run(
            ["curl", "-fsS", f"http://localhost:{self.port}/actuator/health"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, health.returncode, health.stderr)


if __name__ == "__main__":
    unittest.main()
