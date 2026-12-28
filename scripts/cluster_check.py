#!/usr/bin/env python3
"""Start Notaire on a throwaway cluster, check the four services, remove the cluster.

PASS is 0, FAIL is 1, NOT RUN is 2. A step that did not run is never PASS.
Issue #2641, NOTA-22.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
KUSTOMIZE_ROOT = ROOT / "deploy" / "kustomize"
STAGING = KUSTOMIZE_ROOT / "overlays" / "staging"
SECRETS = KUSTOMIZE_ROOT / "base" / "secrets.yaml"
PREVIOUS = "infra-v1.1.2"
PASS = 0
FAIL = 1
NOT_RUN = 2
NAMESPACE = "notaire"
SERVICES = {
    "postgres": {
        "user": 999,
        "writable": ("/var/lib/postgresql/data", "/var/run/postgresql"),
        "outside": "/nota22-outside",
    },
    "backend": {
        "user": 1000,
        "writable": ("/tmp",),
        "outside": "/nota22-outside",
    },
    "frontend": {
        "user": 1001,
        "writable": (),
        "outside": "/nota22-outside",
    },
    "reverse-proxy": {
        "user": 101,
        "writable": ("/tmp",),
        "outside": "/nota22-outside",
    },
}
REFUSED = (
    "Read-only file system",
    "EROFS",
    "Permission denied",
    "EACCES",
)
SECRET_KEYS = (
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "SPRING_DATASOURCE_URL",
    "JWT_SECRET",
    "ACTUATOR_USER",
    "ACTUATOR_PASSWORD",
    "APP_ADMIN_USER",
    "APP_ADMIN_PASSWORD",
    "POSTGRES_EXPORTER_USER",
    "POSTGRES_EXPORTER_PASSWORD",
    "NOTAIRE_MFA_ENCRYPTION_KEY",
)


class Check:
    def __init__(self, quiet_minutes: int):
        self.quiet_minutes = quiet_minutes
        self.work: Path | None = None
        self.kubeconfig: Path | None = None
        self.cluster: str | None = None
        self.created = False
        self.secret_values: list[str] = []
        self._secrets: dict[str, dict] = {}
        self._ready_restarts: dict[str, dict[str, int]] = {}
        self.env = os.environ.copy()

    def say(self, text: str) -> None:
        for value in self.secret_values:
            if value and value in text:
                text = text.replace(value, "<secret>")
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    def not_run(self, reason: str) -> int:
        self.say(f"NOT RUN: {reason}")
        return NOT_RUN

    def fail(self, service: str, reason: str) -> int:
        self.say(f"FAIL {service}: {reason}")
        return FAIL

    def which(self, name: str) -> str | None:
        return shutil.which(name)

    def run(self, argv: list[str], stdin: str | None = None, timeout: int = 120, cwd: Path | None = None):
        return subprocess.run(
            argv,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=self.env,
            cwd=str(cwd or ROOT),
        )

    def kubectl(self, args: list[str], stdin: str | None = None, timeout: int = 120):
        return self.run(["kubectl", *args], stdin=stdin, timeout=timeout)

    def prepare_env(self) -> None:
        tmp_root = os.environ.get("TMPDIR") or tempfile.gettempdir()
        if self.work is None:
            self.work = Path(tempfile.mkdtemp(prefix="nota22-cluster-", dir=tmp_root))
        self.kubeconfig = self.work / "kubeconfig"
        if not self.kubeconfig.exists():
            self.kubeconfig.write_text("", encoding="utf-8")
        self.env["KUBECONFIG"] = str(self.kubeconfig)

    def missing_tool(self) -> str | None:
        for name in ("kind", "kubectl", "kustomize", "docker"):
            if not self.which(name):
                return f"{name} is not on PATH"
        docker = self.run(["docker", "info"], timeout=30)
        if docker.returncode != 0:
            return "docker is not reachable"
        return None

    def previous_missing(self) -> str | None:
        result = self.run(["git", "rev-parse", "--verify", f"{PREVIOUS}^{{commit}}"])
        if result.returncode != 0:
            return f"previous release {PREVIOUS} is not in the git history"
        return None

    def setup_cluster(self) -> str | None:
        self.prepare_env()
        self.cluster = f"nota22-{os.getpid()}"
        created = self.run(
            [
                "kind",
                "create",
                "cluster",
                "--name",
                self.cluster,
                "--kubeconfig",
                str(self.kubeconfig),
            ],
            timeout=300,
        )
        if created.returncode != 0:
            return created.stderr or created.stdout or "kind create cluster failed"
        self.created = True
        return None

    def remove_cluster(self) -> str | None:
        if not self.cluster:
            return None
        deleted = self.run(
            ["kind", "delete", "cluster", "--name", self.cluster],
            timeout=180,
        )
        if deleted.returncode != 0:
            return self.cluster
        listed = self.run(["kind", "get", "clusters"], timeout=30)
        names = (listed.stdout or "").split()
        if self.cluster in names:
            return self.cluster
        self.created = False
        return None

    def load_images(self) -> None:
        backend = os.environ.get("BACKEND_IMAGE")
        frontend = os.environ.get("FRONTEND_IMAGE")
        for image in (backend, frontend):
            if image:
                self.run(
                    ["kind", "load", "docker-image", image, "--name", self.cluster or ""],
                    timeout=180,
                )

    def secret_keys(self) -> list[str]:
        if yaml is None or not SECRETS.is_file():
            return list(SECRET_KEYS)
        data = yaml.safe_load(SECRETS.read_text(encoding="utf-8")) or {}
        keys = list((data.get("stringData") or {}).keys())
        return keys or list(SECRET_KEYS)

    def make_secret(self, namespace: str) -> dict:
        cached = self._secrets.get(namespace)
        if cached is not None:
            values = cached["stringData"]
            self._remember_secret(values)
            return cached
        values = {}
        db = "nota22"
        user = "nota22"
        password = secrets.token_urlsafe(18)
        for key in self.secret_keys():
            if key == "POSTGRES_DB":
                values[key] = db
            elif key == "POSTGRES_USER":
                values[key] = user
            elif key == "SPRING_DATASOURCE_URL":
                values[key] = f"jdbc:postgresql://postgres:5432/{db}"
            elif key == "JWT_SECRET":
                values[key] = secrets.token_urlsafe(32)
            elif key == "NOTAIRE_MFA_ENCRYPTION_KEY":
                values[key] = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
            elif key.endswith("PASSWORD"):
                values[key] = password if key == "POSTGRES_PASSWORD" else secrets.token_urlsafe(18)
            elif key.endswith("USER"):
                values[key] = "nota22" + key.lower()[:6]
            else:
                values[key] = secrets.token_urlsafe(16)
        self._remember_secret(values)
        secret = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "notaire-secrets", "namespace": namespace},
            "type": "Opaque",
            "stringData": values,
        }
        self._secrets[namespace] = secret
        return secret

    def _remember_secret(self, values: dict) -> None:
        for value in values.values():
            if len(value) >= 8 and value not in self.secret_values:
                self.secret_values.append(value)
        password = values.get("POSTGRES_PASSWORD", "")
        self._admin_user = values.get("APP_ADMIN_USER", "admin")
        self._admin_password = values.get("APP_ADMIN_PASSWORD", password)

    def render(self, overlay: Path) -> list:
        binary = self.which("kustomize") or "kustomize"
        result = self.run([binary, "build", str(overlay)], timeout=60)
        if result.returncode != 0:
            raise RuntimeError(result.stderr or result.stdout or "kustomize build failed")
        if yaml is None:
            raise RuntimeError("PyYAML is required")
        return [doc for doc in yaml.safe_load_all(result.stdout) if doc]

    def rewrite_images(self, docs: list) -> list:
        backend = os.environ.get("BACKEND_IMAGE")
        frontend = os.environ.get("FRONTEND_IMAGE")
        if not backend and not frontend:
            return docs
        for doc in docs:
            if doc.get("kind") != "Deployment":
                continue
            spec = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
            for container in spec.get("containers") or []:
                image = container.get("image") or ""
                if backend and "backend" in image:
                    container["image"] = backend
                if frontend and "frontend" in image:
                    container["image"] = frontend
        return docs

    def without_placeholder(self, docs: list) -> list:
        kept = []
        for doc in docs:
            meta = doc.get("metadata") or {}
            labels = meta.get("labels") or {}
            if doc.get("kind") == "Secret" and (
                meta.get("name") == "notaire-secrets" or labels.get("app") == "notaire-secrets"
            ):
                continue
            kept.append(doc)
        return kept

    def apply_docs(self, docs: list) -> subprocess.CompletedProcess:
        payload = yaml.safe_dump_all(docs, sort_keys=False)
        return self.kubectl(["apply", "-f", "-"], stdin=payload, timeout=120)

    def ensure_namespace(self, name: str) -> None:
        self.kubectl(
            ["create", "namespace", name],
            timeout=30,
        )

    def wait_ready(self, namespace: str) -> tuple[str, str] | None:
        deadline = time.time() + 600
        last = "cluster"
        for service in SERVICES:
            last = service
            remaining = int(deadline - time.time())
            if remaining <= 0:
                return service, "is not ready"
            waited = self.kubectl(
                [
                    "-n",
                    namespace,
                    "rollout",
                    "status",
                    f"deploy/{service}",
                    f"--timeout={remaining}s",
                ],
                timeout=remaining + 20,
            )
            if waited.returncode != 0:
                reason = (waited.stderr or waited.stdout or "is not ready").strip()
                named = service
                for candidate in SERVICES:
                    if candidate in reason:
                        named = candidate
                        break
                return named, reason or "is not ready"
        if time.time() > deadline:
            return last, "is not ready"
        self._record_ready_restarts(namespace)
        return None

    def _container_key(self, service: str, container: dict) -> str:
        return f"{service}/{container.get('name') or service}"

    def _restart_counts(self, namespace: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for pod in self.pods(namespace) or []:
            service = self.pod_service(pod)
            for container in (pod.get("status") or {}).get("containerStatuses") or []:
                counts[self._container_key(service, container)] = int(
                    container.get("restartCount") or 0
                )
        return counts

    def _record_ready_restarts(self, namespace: str) -> None:
        counts = self._restart_counts(namespace)
        self._ready_restarts[namespace] = counts
        for key, count in counts.items():
            if count > 0:
                service = key.split("/", 1)[0]
                self.say(f"NOTE {service}: restarted {count} time(s) before ready")

    def pods(self, namespace: str) -> list | None:
        result = self.kubectl(["-n", namespace, "get", "pods", "-o", "json"], timeout=30)
        if result.returncode != 0 or not (result.stdout or "").strip():
            return None
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            return None
        return list(data.get("items") or [])

    def pod_service(self, pod: dict) -> str:
        labels = (pod.get("metadata") or {}).get("labels") or {}
        name = labels.get("app") or (pod.get("metadata") or {}).get("name") or "unknown"
        for service in SERVICES:
            if name == service or str(name).startswith(service):
                return service
        return str(name)

    def inspect_pods(self, namespace: str) -> tuple[str, str] | None:
        items = self.pods(namespace)
        if items is None:
            return "cluster", "pods could not be listed"
        if not items:
            return "cluster", "no pods are present"
        baseline = self._ready_restarts.get(namespace)
        if baseline is None:
            self._record_ready_restarts(namespace)
            baseline = self._ready_restarts.get(namespace) or {}
        for pod in items:
            service = self.pod_service(pod)
            status = pod.get("status") or {}
            for container in status.get("containerStatuses") or []:
                if container.get("ready") is False:
                    return service, "is not ready"
                count = int(container.get("restartCount") or 0)
                if count > baseline.get(self._container_key(service, container), 0):
                    return service, "restarted"
            if status.get("phase") not in (None, "Running"):
                return service, f"phase {status.get('phase')}"
        return None

    def scan_logs(self, namespace: str) -> tuple[str, str] | None:
        for service in SERVICES:
            logs = self.kubectl(
                ["-n", namespace, "logs", f"deploy/{service}", "--tail=200"],
                timeout=30,
            )
            text = (logs.stdout or "") + (logs.stderr or "")
            for marker in REFUSED:
                if marker in text:
                    named = service
                    for candidate in SERVICES:
                        if candidate in text:
                            named = candidate
                            break
                    return named, f"refused write ({marker})"
        events = self.kubectl(["-n", namespace, "get", "events", "-o", "json"], timeout=30)
        text = events.stdout or ""
        for marker in REFUSED:
            if marker in text:
                for candidate in SERVICES:
                    if candidate in text:
                        return candidate, f"refused write ({marker})"
                return "cluster", f"refused write ({marker})"
        return None

    def exec_in(self, namespace: str, service: str, argv: list[str]):
        return self.kubectl(
            ["-n", namespace, "exec", f"deploy/{service}", "--", *argv],
            timeout=30,
        )

    def inspect_restrictions(self, namespace: str) -> tuple[str, str] | None:
        for service, expected in SERVICES.items():
            status = self.exec_in(namespace, service, ["cat", "/proc/1/status"])
            text = status.stdout or ""
            uid = None
            cap = None
            nnp = None
            seccomp = None
            for line in text.splitlines():
                if line.startswith("Uid:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        uid = parts[1]
                elif line.startswith("CapEff:"):
                    cap = line.split()[-1]
                elif line.startswith("NoNewPrivs:"):
                    nnp = line.split()[-1]
                elif line.startswith("Seccomp:"):
                    seccomp = line.split()[-1]
            if uid in (None, "0"):
                return service, "process is root"
            if uid != str(expected["user"]):
                return service, f"process user is {uid}, not {expected['user']}"
            if not cap or set(cap) != {"0"}:
                return service, "effective capabilities are not empty"
            if nnp != "1":
                return service, "privilege escalation is still allowed"
            if seccomp != "2":
                return service, "system call filter is not active"
            outside = self.exec_in(namespace, service, ["touch", expected["outside"]])
            if outside.returncode == 0:
                return service, "a write outside the declared places was accepted"
            for place in expected["writable"]:
                inside = self.exec_in(
                    namespace,
                    service,
                    ["touch", f"{place.rstrip('/')}/.nota22-write"],
                )
                if inside.returncode != 0:
                    return service, f"a write inside {place} was refused"
        return None

    def proxy_url(self, namespace: str) -> tuple[str, subprocess.Popen | None]:
        port = "18080"
        proc = subprocess.Popen(
            [
                "kubectl",
                "-n",
                namespace,
                "port-forward",
                "svc/reverse-proxy",
                f"{port}:80",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self.env,
        )
        time.sleep(1)
        return f"http://127.0.0.1:{port}", proc

    def http(self, url: str, data: bytes | None = None, headers: dict | None = None, method: str | None = None):
        request = urllib.request.Request(url, data=data, method=method)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as error:
            return error.code, error.read(), dict(error.headers)
        except Exception as error:  # noqa: BLE001
            return 0, str(error).encode(), {}

    def user_path(self, namespace: str) -> tuple[str, str] | None:
        base, proc = self.proxy_url(namespace)
        try:
            status, body, _headers = self.http(base + "/")
            if status != 200:
                return "reverse-proxy", f"page did not open ({status})"
            login_body = json.dumps(
                {"name": self._admin_user, "password": self._admin_password}
            ).encode()
            status, body, headers = self.http(
                base + "/api/v1/users/login",
                data=login_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            if status != 200:
                return "backend", f"sign-in failed ({status})"
            cookie = headers.get("Set-Cookie") or headers.get("set-cookie") or ""
            token = ""
            try:
                payload = json.loads(body.decode() or "{}")
                token = payload.get("token") or ""
                if payload.get("valid") is False and not token and not cookie:
                    return "backend", "sign-in did not issue a session"
            except json.JSONDecodeError:
                payload = {}
            auth = {"Content-Type": "application/json"}
            if cookie:
                auth["Cookie"] = cookie.split(";", 1)[0]
            if token:
                auth["Authorization"] = f"Bearer {token}"
            person = {
                "firstName": "Nota",
                "lastName": "Check",
                "identificationNumber": "26410022",
                "isClient": True,
            }
            status, body, _headers = self.http(
                base + "/api/v1/people",
                data=json.dumps(person).encode(),
                headers=auth,
                method="POST",
            )
            if status not in (200, 201):
                return "backend", f"a record was not saved ({status})"
            try:
                saved = json.loads(body.decode() or "{}")
            except json.JSONDecodeError:
                saved = {}
            person_id = saved.get("personId") or saved.get("id") or saved.get("idPerson")
            if not person_id:
                return "backend", "saved record has no id"
            status, body, _headers = self.http(
                base + f"/api/v1/people/{person_id}",
                headers=auth,
            )
            if status != 200:
                return "backend", f"saved record was not read back ({status})"
            status, body, headers = self.http(
                base + "/api/v1/reports/index-book?year=2026",
                headers=auth,
            )
            if status != 200 or not (body or b"").startswith(b"%PDF"):
                return "backend", "index-book report was not a PDF"
            status, _body, _headers = self.http(base + "/actuator/health")
            if status != 200:
                return "reverse-proxy", f"health was {status}"
            status, _body, _headers = self.http(base + "/actuator/prometheus")
            if status != 404:
                return "reverse-proxy", f"operations path was {status}, not 404"
            return None
        finally:
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def quiet(self, namespace: str) -> tuple[str, str] | None:
        if self.quiet_minutes <= 0:
            return self.inspect_pods(namespace)
        deadline = time.time() + self.quiet_minutes * 60
        while time.time() < deadline:
            problem = self.inspect_pods(namespace)
            if problem:
                return problem
            time.sleep(min(15, max(1, deadline - time.time())))
        return self.inspect_pods(namespace)

    def with_lasting_volume(self, docs: list) -> list:
        kept = []
        for doc in docs:
            if doc.get("kind") == "Deployment" and (doc.get("metadata") or {}).get("name") == "postgres":
                spec = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
                volumes = []
                for volume in spec.get("volumes") or []:
                    if volume.get("name") == "postgres-data":
                        volumes.append(
                            {
                                "name": "postgres-data",
                                "persistentVolumeClaim": {"claimName": "postgres-data"},
                            }
                        )
                    else:
                        volumes.append(volume)
                spec["volumes"] = volumes
            kept.append(doc)
        kept.append(
            {
                "apiVersion": "v1",
                "kind": "PersistentVolumeClaim",
                "metadata": {"name": "postgres-data"},
                "spec": {
                    "accessModes": ["ReadWriteOnce"],
                    "resources": {"requests": {"storage": "1Gi"}},
                },
            }
        )
        return kept

    def with_pgdata(self, docs: list, pgdata: str) -> list:
        for doc in docs:
            if doc.get("kind") != "Deployment":
                continue
            if (doc.get("metadata") or {}).get("name") != "postgres":
                continue
            spec = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
            for container in spec.get("containers") or []:
                env = list(container.get("env") or [])
                env = [item for item in env if item.get("name") != "PGDATA"]
                env.append({"name": "PGDATA", "value": pgdata})
                container["env"] = env
        return docs

    def apply_release(
        self,
        namespace: str,
        overlay: Path,
        lasting: bool = False,
        pgdata: str | None = None,
    ) -> tuple[str, str] | None:
        self.ensure_namespace(namespace)
        secret = self.make_secret(namespace)
        applied = self.kubectl(
            ["apply", "-f", "-"],
            stdin=yaml.safe_dump(secret, sort_keys=False),
            timeout=60,
        )
        if applied.returncode != 0:
            return "cluster", "throwaway Secret was not applied"
        try:
            docs = self.rewrite_images(self.without_placeholder(self.render(overlay)))
        except RuntimeError as error:
            return "cluster", str(error)
        if lasting:
            docs = self.with_lasting_volume(docs)
        if pgdata:
            docs = self.with_pgdata(docs, pgdata)
        for doc in docs:
            meta = doc.setdefault("metadata", {})
            meta["namespace"] = namespace
        applied = self.apply_docs(docs)
        if applied.returncode != 0:
            return "cluster", (applied.stderr or applied.stdout or "apply failed").strip()
        return None

    def run_r1(self) -> int:
        problem = self.apply_release(NAMESPACE, STAGING)
        if problem:
            return self.fail(*problem)
        problem = self.wait_ready(NAMESPACE)
        if problem:
            return self.fail(*problem)
        problem = self.inspect_pods(NAMESPACE)
        if problem:
            return self.fail(*problem)
        problem = self.scan_logs(NAMESPACE)
        if problem:
            return self.fail(*problem)
        problem = self.quiet(NAMESPACE)
        if problem:
            return self.fail(*problem)
        problem = self.inspect_restrictions(NAMESPACE)
        if problem:
            return self.fail(*problem)
        problem = self.user_path(NAMESPACE)
        if problem:
            return self.fail(*problem)
        return PASS

    def extract_previous(self) -> Path:
        assert self.work is not None
        tree = self.work / "previous"
        if tree.exists():
            shutil.rmtree(tree)
        tree.mkdir()
        archive_path = self.work / "previous.tar"
        with archive_path.open("wb") as handle:
            result = subprocess.run(
                ["git", "archive", PREVIOUS, "deploy/kustomize"],
                stdout=handle,
                stderr=subprocess.PIPE,
                cwd=str(ROOT),
                env=self.env,
            )
        if result.returncode != 0:
            raise RuntimeError(f"cannot read {PREVIOUS} manifests")
        subprocess.run(["tar", "-xf", str(archive_path), "-C", str(tree)], check=True)
        return tree / "deploy" / "kustomize" / "overlays" / "staging"

    def sql(self, namespace: str, statement: str) -> str:
        result = self.exec_in(
            namespace,
            "postgres",
            ["psql", "-U", "nota22", "-d", "nota22", "-tAc", statement],
        )
        if result.returncode != 0:
            raise RuntimeError(
                (result.stderr or result.stdout or "database query failed").strip()
            )
        return (result.stdout or "").strip()

    def counts(self, namespace: str) -> tuple[str, str]:
        tables = self.sql(
            namespace,
            "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1",
        )
        rows = []
        for table in [line for line in tables.splitlines() if line.strip()]:
            count = self.sql(namespace, f'SELECT count(*) FROM "{table}"')
            rows.append(f"{table}={count}")
        history = self.sql(
            namespace,
            "SELECT version, checksum, success FROM flyway_schema_history ORDER BY installed_rank",
        )
        return "\n".join(rows), history

    def scale(self, namespace: str, replicas: int) -> None:
        for service in SERVICES:
            self.kubectl(
                [
                    "-n",
                    namespace,
                    "scale",
                    f"deploy/{service}",
                    f"--replicas={replicas}",
                ],
                timeout=60,
            )
        if replicas == 0:
            self.kubectl(
                ["-n", namespace, "wait", "--for=delete", "pod", "--all", "--timeout=180s"],
                timeout=200,
            )

    def run_lasting(self, namespace: str, first: str) -> int:
        overlay_now = STAGING
        try:
            overlay_old = self.extract_previous()
        except (RuntimeError, subprocess.CalledProcessError) as error:
            return self.not_run(str(error))
        if first == "previous":
            problem = self.apply_release(namespace, overlay_old, lasting=True)
        else:
            problem = self.apply_release(namespace, overlay_now, lasting=True)
        if problem:
            return self.fail(*problem)
        problem = self.wait_ready(namespace)
        if problem:
            return self.fail(*problem)
        self.kubectl(
            ["-n", namespace, "scale", "deploy/backend", "--replicas=0"],
            timeout=60,
        )
        try:
            before_rows, before_history = self.counts(namespace)
        except RuntimeError as error:
            return self.fail("postgres", str(error))
        if first == "previous":
            problem = self.apply_release(namespace, overlay_now, lasting=True)
            if problem:
                return self.fail(*problem)
            problem = self.wait_ready(namespace)
            if problem:
                return self.fail(*problem)
            self.kubectl(
                ["-n", namespace, "delete", "pod", "-l", "app=postgres", "--wait=true"],
                timeout=180,
            )
            problem = self.wait_ready(namespace)
            if problem:
                return self.fail(*problem)
        self.kubectl(
            ["-n", namespace, "scale", "deploy/backend", "--replicas=0"],
            timeout=60,
        )
        try:
            after_rows, after_history = self.counts(namespace)
        except RuntimeError as error:
            return self.fail("postgres", str(error))
        if before_rows != after_rows or before_history != after_history:
            return self.fail("postgres", "row counts or migration history changed")
        try:
            folder = self.sql(namespace, "show data_directory")
        except RuntimeError as error:
            return self.fail("postgres", str(error))
        self.scale(namespace, 0)
        nested = (
            "/var/lib/postgresql/data/pgdata"
            if folder.rstrip("/").endswith("/pgdata")
            else None
        )
        problem = self.apply_release(
            namespace, overlay_old, lasting=True, pgdata=nested
        )
        if problem:
            return self.fail(*problem)
        problem = self.wait_ready(namespace)
        if problem:
            return self.fail(*problem)
        self.kubectl(
            ["-n", namespace, "scale", "deploy/backend", "--replicas=0"],
            timeout=60,
        )
        try:
            undo_rows, undo_history = self.counts(namespace)
        except RuntimeError as error:
            return self.fail("postgres", str(error))
        if undo_rows != before_rows or undo_history != before_history:
            return self.fail("postgres", "undo changed row counts or migration history")
        return PASS

    def execute(self) -> int:
        self.prepare_env()
        missing = self.missing_tool()
        if missing:
            return self.not_run(missing)
        previous = self.previous_missing()
        if previous:
            return self.not_run(previous)
        created = self.setup_cluster()
        if created:
            leftover = self.remove_cluster()
            if leftover:
                return self.fail(leftover, "cluster could not be removed")
            return self.fail("cluster", created)
        self.load_images()
        code = self.run_r1()
        if code != PASS:
            return code
        code = self.run_lasting("notaire-r2", "previous")
        if code != PASS:
            return code
        code = self.run_lasting("notaire-r3", "hardened")
        if code != PASS:
            return code
        self.say(f"PASS quiet-minutes={self.quiet_minutes}")
        return PASS


CHECK: Check | None = None


def _cleanup_and_exit(code: int) -> int:
    global CHECK
    if CHECK is None:
        return code
    leftover = CHECK.remove_cluster()
    if leftover:
        CHECK.fail(leftover, "cluster could not be removed")
        return FAIL
    if CHECK.work and CHECK.work.exists():
        shutil.rmtree(CHECK.work, True)
    return code


def _on_signal(signum, _frame) -> None:
    code = _cleanup_and_exit(FAIL)
    raise SystemExit(code)


def main(argv: list[str] | None = None) -> int:
    global CHECK
    parser = argparse.ArgumentParser(description="Check Notaire on a throwaway cluster")
    parser.add_argument("--quiet-minutes", type=int, default=10)
    args = parser.parse_args(argv)
    CHECK = Check(args.quiet_minutes)
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    try:
        code = CHECK.execute()
    except Exception as error:  # noqa: BLE001
        CHECK.fail("cluster", str(error))
        code = FAIL
    return _cleanup_and_exit(code)


if __name__ == "__main__":
    sys.exit(main())
