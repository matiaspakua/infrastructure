#!/usr/bin/env python3
"""Kubernetes services run without root (#2641, NOTA-22).

Imported by test_staging_kustomize.py, which verify.sh already runs.
Each failure names the service and the restriction.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

import test_staging_kustomize as staging
from _layout import ADOPTER_CHECKOUT, INFRA, REPO_ROOT

INFRA = Path(INFRA)
REPO_ROOT = Path(REPO_ROOT)
KUSTOMIZE_ROOT = INFRA / "deploy" / "kustomize"
BASE_DIR = KUSTOMIZE_ROOT / "base"
STAGING_DIR = KUSTOMIZE_ROOT / "overlays" / "staging"
PROD_DIR = KUSTOMIZE_ROOT / "overlays" / "prod"
NGINX = BASE_DIR / "nginx.conf"
SECRETS = BASE_DIR / "secrets.yaml"
OPERATION = INFRA / "docs" / "OPERATION.md"
ENVIRONMENTS = INFRA / "docs" / "ENVIRONMENTS.md"
CI = INFRA / ".github" / "workflows" / "ci.yml"
COMPOSE = REPO_ROOT / "docker-compose.prod.yml"

RENDER_PATHS = (
    ("base", BASE_DIR),
    ("staging", STAGING_DIR),
    ("prod", PROD_DIR),
)

# Users and writable places of the plan. The page and the manifests must match.
SERVICES = {
    "postgres": {
        "user": 999,
        "group": 999,
        "writable": ("/var/lib/postgresql/data", "/var/run/postgresql"),
    },
    "backend": {
        "user": 1000,
        "group": 1000,
        "writable": ("/tmp",),
    },
    "frontend": {
        "user": 1001,
        "group": 1001,
        "writable": (),
    },
    "reverse-proxy": {
        "user": 101,
        "group": 101,
        "writable": ("/tmp",),
    },
}

RESTRICTIONS = (
    "non-root user",
    "read-only file system",
    "no privilege escalation",
    "no capabilities",
    "default system call filter",
)

DATA_DIR = "/var/lib/postgresql/data"
LOST_FOUND = "lost+found"


def render(path: Path) -> list:
    return staging.kustomize_build(str(path))


def deployments_by_app(docs: list) -> dict:
    found = {}
    for item in staging.resources_by_kind(docs, "Deployment"):
        name = staging.app_label(item)
        if name:
            found[name] = item
    return found


def pod_spec(deployment: dict) -> dict:
    return ((deployment.get("spec") or {}).get("template") or {}).get("spec") or {}


def containers_of(deployment: dict) -> list:
    spec = pod_spec(deployment)
    found = []
    for container in spec.get("initContainers") or []:
        found.append(("init", container))
    for container in spec.get("containers") or []:
        found.append(("container", container))
    return found


def combined(pod: dict, container: dict, key: str):
    container_sc = container.get("securityContext") or {}
    if key in container_sc:
        return container_sc.get(key)
    return (pod.get("securityContext") or {}).get(key)


def capabilities_dropped(pod: dict, container: dict) -> bool:
    caps = combined(pod, container, "capabilities") or {}
    dropped = [str(item).upper() for item in (caps.get("drop") or [])]
    added = caps.get("add") or []
    return "ALL" in dropped and not added


def restriction_failures(docs: list, source: str) -> list[str]:
    """Return one message per missing or loose restriction."""
    failures = []
    deployments = deployments_by_app(docs)
    for service in SERVICES:
        deployment = deployments.get(service)
        if deployment is None:
            failures.append(f"{source} {service}: Deployment is missing")
            continue
        spec = pod_spec(deployment)
        if spec.get("hostNetwork") is True:
            failures.append(f"{source} {service}: host network is refused")
        if spec.get("hostPID") is True:
            failures.append(f"{source} {service}: host processes are refused")
        if spec.get("hostIPC") is True:
            failures.append(f"{source} {service}: host IPC is refused")
        expected = SERVICES[service]
        found_containers = containers_of(deployment)
        if not found_containers:
            failures.append(f"{source} {service}: no container is declared")
            continue
        for kind, container in found_containers:
            label = f"{source} {service} {kind} {container.get('name') or '?'}"
            if container.get("securityContext", {}).get("privileged") is True:
                failures.append(f"{label}: privileged is refused")
            run_as_non_root = combined(spec, container, "runAsNonRoot")
            run_as_user = combined(spec, container, "runAsUser")
            run_as_group = combined(spec, container, "runAsGroup")
            if run_as_non_root is not True or run_as_user in (None, 0) or run_as_user != expected["user"]:
                failures.append(
                    f"{label}: non-root user is missing or loose "
                    f"(runAsNonRoot={run_as_non_root!r}, runAsUser={run_as_user!r})"
                )
            if run_as_group != expected["group"]:
                failures.append(
                    f"{label}: non-root user is missing or loose "
                    f"(runAsGroup={run_as_group!r})"
                )
            if combined(spec, container, "readOnlyRootFilesystem") is not True:
                failures.append(f"{label}: read-only file system is missing or loose")
            if combined(spec, container, "allowPrivilegeEscalation") is not False:
                failures.append(f"{label}: no privilege escalation is missing or loose")
            if not capabilities_dropped(spec, container):
                failures.append(f"{label}: no capabilities is missing or loose")
            seccomp = combined(spec, container, "seccompProfile") or {}
            if seccomp.get("type") != "RuntimeDefault":
                failures.append(f"{label}: default system call filter is missing or loose")
    return failures


def writable_mounts(deployment: dict) -> set[str]:
    paths = set()
    for _kind, container in containers_of(deployment):
        for mount in container.get("volumeMounts") or []:
            if mount.get("readOnly") is True:
                continue
            path = mount.get("mountPath")
            if path:
                paths.add(path)
    return paths


def volume_for_mount(deployment: dict, mount_path: str) -> dict | None:
    spec = pod_spec(deployment)
    volumes = {item.get("name"): item for item in spec.get("volumes") or []}
    for _kind, container in containers_of(deployment):
        for mount in container.get("volumeMounts") or []:
            if mount.get("mountPath") == mount_path:
                return volumes.get(mount.get("name"))
    return None


def copy_kustomize(target: Path) -> Path:
    destination = target / "kustomize"
    shutil.copytree(KUSTOMIZE_ROOT, destination)
    return destination


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def dump_yaml(path: Path, data) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def deployment_file(service: str) -> str:
    return {
        "postgres": "postgres-deployment.yaml",
        "backend": "backend-deployment.yaml",
        "frontend": "frontend-deployment.yaml",
        "reverse-proxy": "reverse-proxy-deployment.yaml",
    }[service]


def ensure_security(container: dict) -> dict:
    context = container.setdefault("securityContext", {})
    return context


def loosen_restriction(deployment: dict, restriction: str) -> None:
    spec = pod_spec(deployment)
    pod_sc = spec.setdefault("securityContext", {})
    containers = spec.get("containers") or []
    if not containers:
        raise AssertionError("deployment has no container to loosen")
    container = containers[0]
    container_sc = ensure_security(container)
    if restriction == "non-root user":
        pod_sc["runAsNonRoot"] = False
        pod_sc["runAsUser"] = 0
        container_sc["runAsNonRoot"] = False
        container_sc["runAsUser"] = 0
    elif restriction == "read-only file system":
        container_sc["readOnlyRootFilesystem"] = False
    elif restriction == "no privilege escalation":
        container_sc["allowPrivilegeEscalation"] = True
    elif restriction == "no capabilities":
        container_sc["capabilities"] = {"drop": []}
    elif restriction == "default system call filter":
        pod_sc["seccompProfile"] = {"type": "Unconfined"}
        container_sc["seccompProfile"] = {"type": "Unconfined"}
    else:
        raise AssertionError(f"unknown restriction {restriction}")


def remove_restriction(deployment: dict, restriction: str) -> None:
    spec = pod_spec(deployment)
    pod_sc = spec.setdefault("securityContext", {})
    containers = spec.get("containers") or []
    container_sc = ensure_security(containers[0])
    if restriction == "non-root user":
        pod_sc.pop("runAsNonRoot", None)
        pod_sc.pop("runAsUser", None)
        pod_sc.pop("runAsGroup", None)
        container_sc.pop("runAsNonRoot", None)
        container_sc.pop("runAsUser", None)
        container_sc.pop("runAsGroup", None)
    elif restriction == "read-only file system":
        container_sc.pop("readOnlyRootFilesystem", None)
    elif restriction == "no privilege escalation":
        container_sc.pop("allowPrivilegeEscalation", None)
    elif restriction == "no capabilities":
        container_sc.pop("capabilities", None)
    elif restriction == "default system call filter":
        pod_sc.pop("seccompProfile", None)
        container_sc.pop("seccompProfile", None)
    else:
        raise AssertionError(f"unknown restriction {restriction}")


def add_unrestricted_init(deployment: dict) -> None:
    spec = pod_spec(deployment)
    spec.setdefault("initContainers", []).append(
        {
            "name": "unrestricted-init",
            "image": "busybox:1.36",
            "command": ["true"],
        }
    )


def overlay_patch(service: str, restriction: str, loosen: bool) -> str:
    if restriction == "non-root user":
        if loosen:
            body = (
                "spec:\n"
                "  template:\n"
                "    spec:\n"
                "      securityContext:\n"
                "        runAsNonRoot: false\n"
                "        runAsUser: 0\n"
            )
        else:
            body = (
                "spec:\n"
                "  template:\n"
                "    spec:\n"
                "      securityContext:\n"
                "        runAsNonRoot: null\n"
                "        runAsUser: null\n"
            )
    elif restriction == "read-only file system":
        value = "false" if loosen else "null"
        body = (
            "spec:\n"
            "  template:\n"
            "    spec:\n"
            "      containers:\n"
            f"        - name: {service}\n"
            "          securityContext:\n"
            f"            readOnlyRootFilesystem: {value}\n"
        )
    elif restriction == "no privilege escalation":
        value = "true" if loosen else "null"
        body = (
            "spec:\n"
            "  template:\n"
            "    spec:\n"
            "      containers:\n"
            f"        - name: {service}\n"
            "          securityContext:\n"
            f"            allowPrivilegeEscalation: {value}\n"
        )
    elif restriction == "no capabilities":
        body = (
            "spec:\n"
            "  template:\n"
            "    spec:\n"
            "      containers:\n"
            f"        - name: {service}\n"
            "          securityContext:\n"
            "            capabilities:\n"
            "              drop: []\n"
        )
    elif restriction == "default system call filter":
        body = (
            "spec:\n"
            "  template:\n"
            "    spec:\n"
            "      securityContext:\n"
            "        seccompProfile:\n"
            "          type: Unconfined\n"
        )
    else:
        raise AssertionError(f"unknown restriction {restriction}")
    return (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        f"  name: {service}\n"
        "  namespace: notaire\n"
        f"{body}"
    )


def append_overlay_patch(overlay_dir: Path, patch_text: str, patch_name: str) -> None:
    patch_path = overlay_dir / patch_name
    patch_path.write_text(patch_text, encoding="utf-8")
    kustomization = overlay_dir / "kustomization.yaml"
    data = load_yaml(kustomization)
    patches = list(data.get("patches") or [])
    patches.append({"path": patch_name})
    data["patches"] = patches
    dump_yaml(kustomization, data)


def postgres_container(docs: list) -> dict:
    deployment = deployments_by_app(docs)["postgres"]
    containers = pod_spec(deployment).get("containers") or []
    if not containers:
        raise AssertionError("postgres Deployment has no container")
    return containers[0]


def command_argv(container: dict) -> list[str]:
    command = container.get("command")
    args = container.get("args") or []
    if not command:
        raise AssertionError(
            "postgres: the manifest declares no command that chooses the data folder"
        )
    if isinstance(command, str):
        command = [command]
    if isinstance(args, str):
        args = [args]
    return list(command) + list(args)


def run_folder_choice(argv: list[str], volume: Path, record: Path) -> subprocess.CompletedProcess:
    fake_bin = volume.parent / "bin"
    fake_bin.mkdir(exist_ok=True)
    entry = fake_bin / "docker-entrypoint.sh"
    entry.write_text(
        "#!/bin/sh\n"
        f"printf 'PGDATA=%s\\n' \"${{PGDATA:-}}\" > {str(record)!r}\n"
        f"printf 'ARGS=%s\\n' \"$*\" >> {str(record)!r}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    entry.chmod(entry.stat().st_mode | stat.S_IEXEC)
    rewritten = [part.replace(DATA_DIR, str(volume)) for part in argv]
    env = os.environ.copy()
    env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
    env["PGDATA"] = str(volume)
    return subprocess.run(
        rewritten,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(volume),
        timeout=10,
    )


def recorded_pgdata(record: Path) -> str | None:
    if not record.is_file():
        return None
    for line in record.read_text(encoding="utf-8").splitlines():
        if line.startswith("PGDATA="):
            return line.split("=", 1)[1]
    return None


def secret_keys() -> list[str]:
    data = load_yaml(SECRETS)
    return list((data.get("stringData") or {}).keys())


def page_text() -> str:
    return OPERATION.read_text(encoding="utf-8")


def section_after(text: str, heading: str) -> str:
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.strip().lower() == heading.lower() or heading.lower() in line.lower() and line.startswith("#"):
            start = index
            break
    if start is None:
        return ""
    collected = [lines[start]]
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        collected.append(line)
    return "\n".join(collected)


class RestrictionManifestTest(unittest.TestCase):
    """Scenarios 1, 2, 6, 7, 10 and the lasting-data invariant."""

    def test_every_container_declares_the_restrictions(self):
        failures = []
        for source, path in RENDER_PATHS:
            docs = render(path)
            failures.extend(restriction_failures(docs, source))
            deployments = deployments_by_app(docs)
            for service, expected in SERVICES.items():
                deployment = deployments.get(service)
                if deployment is None:
                    continue
                mounts = writable_mounts(deployment)
                wanted = set(expected["writable"])
                if mounts != wanted:
                    failures.append(
                        f"{source} {service}: writable places {sorted(mounts)} "
                        f"are not {sorted(wanted)}"
                    )
                for place in expected["writable"]:
                    volume = volume_for_mount(deployment, place)
                    if volume is None:
                        failures.append(f"{source} {service}: {place} is not mounted")
                        continue
                    if place == DATA_DIR:
                        continue
                    if "emptyDir" not in volume:
                        failures.append(
                            f"{source} {service}: {place} must be an emptyDir, "
                            "not a lasting place"
                        )
        self.assertEqual(failures, [], "\n".join(failures) or "restrictions missing")

    def test_ci_scans_the_manifests(self):
        text = CI.read_text(encoding="utf-8")
        self.assertIn("0.75.0", text, "CI must pin Trivy 0.75.0")
        self.assertRegex(
            text,
            r"--severity[ =]HIGH,CRITICAL",
            "CI must scan HIGH and CRITICAL with no lower severity gate",
        )
        self.assertRegex(
            text,
            r"--exit-code[ =]1",
            "CI must fail the scan with exit code 1",
        )
        self.assertRegex(
            text,
            r"trivy.+deploy",
            "CI must scan the Kubernetes manifests under deploy",
        )
        self.assertNotRegex(
            text,
            r"\|\| true",
            "a scan or render that ends in || true can never fail",
        )

    def test_ci_builds_the_backend_from_the_repository_root(self):
        text = CI.read_text(encoding="utf-8")
        self.assertNotRegex(
            text,
            r"docker build -t notaire-backend:local notaire/backend-api\b",
            "the backend image must not use backend-api as its build context",
        )
        self.assertRegex(
            text,
            r"docker build -t notaire-backend:local -f notaire/backend-api/Dockerfile notaire\b",
            "the backend image needs the Notaire repository root as its context",
        )

    def test_no_finding_is_suppressed(self):
        ignores = list(INFRA.glob(".trivyignore*")) + list(INFRA.glob("**/.trivyignore*"))
        self.assertEqual(ignores, [], f"Trivy ignore files are refused: {ignores}")
        hits = []
        for path in (INFRA / "deploy").rglob("*"):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if "trivy:ignore" in text:
                hits.append(str(path.relative_to(INFRA)))
        self.assertEqual(hits, [], f"trivy:ignore is refused: {hits}")

    def test_proxy_keeps_port_80_and_the_shared_file(self):
        docs = render(STAGING_DIR)
        proxy = deployments_by_app(docs)["reverse-proxy"]
        ports = []
        for _kind, container in containers_of(proxy):
            for item in container.get("ports") or []:
                ports.append(item.get("containerPort"))
        self.assertIn(80, ports, "reverse-proxy must keep container port 80")
        nginx = NGINX.read_text(encoding="utf-8")
        self.assertRegex(nginx, r"listen\s+80\s*;", "shared nginx.conf must listen on 80")
        kustomization = (BASE_DIR / "kustomization.yaml").read_text(encoding="utf-8")
        self.assertIn("nginx.conf", kustomization)
        spec = pod_spec(proxy)
        non_root = False
        for _kind, container in containers_of(proxy):
            if combined(spec, container, "runAsNonRoot") is True:
                non_root = True
        if non_root:
            sysctls = ((spec.get("securityContext") or {}).get("sysctls") or [])
            values = {
                item.get("name"): str(item.get("value"))
                for item in sysctls
            }
            self.assertEqual(
                values.get("net.ipv4.ip_unprivileged_port_start"),
                "80",
                "reverse-proxy: port 80 without root needs the pod sysctl",
            )
        if ADOPTER_CHECKOUT:
            compose = COMPOSE.read_text(encoding="utf-8")
            self.assertIn(
                "infra/deploy/kustomize/base/nginx.conf",
                compose,
                "production compose must keep mounting the shared nginx.conf",
            )

    def test_database_folder_is_chosen_by_what_the_volume_holds(self):
        docs = render(BASE_DIR)
        argv = command_argv(postgres_container(docs))
        cases = []

        def run_case(name, prepare):
            root = Path(tempfile.mkdtemp(prefix="nota22-pgdata-"))
            try:
                volume = root / "volume"
                volume.mkdir()
                prepare(volume)
                record = root / "record"
                result = run_folder_choice(argv, volume, record)
                cases.append((name, volume, record, result))
                return volume, record, result
            except Exception:
                shutil.rmtree(root, True)
                raise

        try:
            volume, record, result = run_case("empty", lambda _volume: None)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(
                recorded_pgdata(record),
                str(volume / "pgdata"),
                "empty volume must create the database in pgdata",
            )

            def only_lost(volume):
                (volume / LOST_FOUND).mkdir()

            volume, record, result = run_case("lost+found", only_lost)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(recorded_pgdata(record), str(volume / "pgdata"))

            def root_version(volume):
                (volume / "PG_VERSION").write_text("16\n", encoding="utf-8")

            volume, record, result = run_case("root PG_VERSION", root_version)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(
                recorded_pgdata(record),
                str(volume),
                "a volume written before this change must open where it is",
            )

            def nested_version(volume):
                nested = volume / "pgdata"
                nested.mkdir()
                (nested / "PG_VERSION").write_text("16\n", encoding="utf-8")

            volume, record, result = run_case("pgdata PG_VERSION", nested_version)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertEqual(recorded_pgdata(record), str(volume / "pgdata"))

            def both(volume):
                (volume / "PG_VERSION").write_text("16\n", encoding="utf-8")
                nested = volume / "pgdata"
                nested.mkdir()
                (nested / "PG_VERSION").write_text("16\n", encoding="utf-8")

            volume, record, result = run_case("both", both)
            self.assertNotEqual(result.returncode, 0, "both folders must stop the start")
            self.assertIsNone(recorded_pgdata(record), "both folders must not start postgres")
            self.assertTrue(
                (result.stderr or result.stdout).strip(),
                "stopping on both folders must say why",
            )

            def junk(volume):
                (volume / "stray").write_text("old\n", encoding="utf-8")

            volume, record, result = run_case("junk", junk)
            self.assertNotEqual(
                result.returncode,
                0,
                "a volume with other files and no PG_VERSION must stop",
            )
            self.assertIsNone(recorded_pgdata(record))
            self.assertTrue((result.stderr or result.stdout).strip())
        finally:
            for _name, volume, _record, _result in cases:
                shutil.rmtree(volume.parent, True)

    def test_two_database_pods_never_share_a_volume(self):
        for source, path in RENDER_PATHS:
            docs = render(path)
            deployment = deployments_by_app(docs)["postgres"]
            strategy = ((deployment.get("spec") or {}).get("strategy") or {}).get("type")
            self.assertEqual(
                strategy,
                "Recreate",
                f"{source} postgres: two database pods must never share a volume",
            )

    def test_lasting_data_is_not_kept_in_a_temporary_place(self):
        docs = render(BASE_DIR)
        deployments = deployments_by_app(docs)
        for service, expected in SERVICES.items():
            deployment = deployments[service]
            for place in writable_mounts(deployment):
                volume = volume_for_mount(deployment, place)
                if place == DATA_DIR:
                    self.assertIsNotNone(volume, "postgres data volume is missing")
                    continue
                self.assertIn(
                    place,
                    expected["writable"],
                    f"{service}: lasting data must not sit in {place}",
                )
                self.assertIn("emptyDir", volume or {}, f"{service}: {place}")

    def test_a_missing_restriction_names_service_and_restriction(self):
        baseline = []
        for source, path in RENDER_PATHS:
            baseline.extend(restriction_failures(render(path), source))
        self.assertEqual(
            baseline,
            [],
            "current manifests must declare every restriction before a mutation "
            "can prove the check names the service and the restriction:\n"
            + "\n".join(baseline),
        )

        problems = []
        for service in SERVICES:
            for restriction in RESTRICTIONS:
                for action in ("removed", "loosened"):
                    with tempfile.TemporaryDirectory(prefix="nota22-base-") as tmp:
                        tree = copy_kustomize(Path(tmp))
                        path = tree / "base" / deployment_file(service)
                        data = load_yaml(path)
                        if action == "removed":
                            remove_restriction(data, restriction)
                        else:
                            loosen_restriction(data, restriction)
                        dump_yaml(path, data)
                        found = restriction_failures(render(tree / "base"), "base")
                        joined = "\n".join(found)
                        if service not in joined or restriction not in joined:
                            problems.append(
                                f"base {service} {restriction} {action}: "
                                f"check did not name both; got {joined!r}"
                            )
                    for overlay in ("staging", "prod"):
                        with tempfile.TemporaryDirectory(prefix="nota22-ov-") as tmp:
                            tree = copy_kustomize(Path(tmp))
                            overlay_dir = tree / "overlays" / overlay
                            append_overlay_patch(
                                overlay_dir,
                                overlay_patch(service, restriction, action == "loosened"),
                                f"mutate-{service}.yaml",
                            )
                            found = restriction_failures(render(overlay_dir), overlay)
                            joined = "\n".join(found)
                            if service not in joined or restriction not in joined:
                                problems.append(
                                    f"{overlay} {service} {restriction} {action}: "
                                    f"check did not name both; got {joined!r}"
                                )
        with tempfile.TemporaryDirectory(prefix="nota22-init-") as tmp:
            tree = copy_kustomize(Path(tmp))
            path = tree / "base" / deployment_file("backend")
            data = load_yaml(path)
            add_unrestricted_init(data)
            dump_yaml(path, data)
            found = restriction_failures(render(tree / "base"), "base")
            joined = "\n".join(found)
            if "backend" not in joined or "unrestricted-init" not in joined:
                problems.append(
                    "added init container without restrictions was not named: "
                    + joined
                )
        self.assertEqual(problems, [], "\n".join(problems))

    def test_missing_kustomize_is_a_fail(self):
        original = staging.find_kustomize

        def missing():
            raise FileNotFoundError(
                "kustomize binary not found on PATH (install kustomize v5+ or set KUSTOMIZE=)"
            )

        staging.find_kustomize = missing
        try:
            try:
                staging.kustomize_build(str(BASE_DIR))
            except unittest.SkipTest as skipped:
                self.fail(
                    "missing kustomize must be a fail, not a skip: " + str(skipped)
                )
            except (AssertionError, FileNotFoundError):
                return
            self.fail("missing kustomize must fail the render")
        finally:
            staging.find_kustomize = original


class RestrictionPageTest(unittest.TestCase):
    """Scenarios 8, 9 and 12, and the two page bugs."""

    def test_page_undo_stops_the_services_first(self):
        text = page_text()
        undo = section_after(text, "## Undo") or section_after(text, "## Rollback")
        self.assertTrue(undo, "the operation page must describe how to undo")
        lowered = undo.lower()
        self.assertRegex(
            lowered,
            r"scale.+(0|zero)|replicas?=0",
            "undo must stop the services first",
        )
        self.assertIn("wait", lowered, "undo must wait after stopping the services")
        apply_at = lowered.find("kubectl apply")
        scale_positions = [
            index
            for index in (lowered.find("scale"), lowered.find("replicas=0"))
            if index >= 0
        ]
        self.assertTrue(scale_positions, "undo must stop the services first")
        if apply_at >= 0:
            self.assertLess(
                min(scale_positions),
                apply_at,
                "undo must stop the services before apply",
            )

    def test_page_undo_covers_both_folders(self):
        text = page_text()
        self.assertIn(
            "show data_directory",
            text,
            "the page must give the command that tells which data folder is in use",
        )
        self.assertIn(
            "PGDATA=/var/lib/postgresql/data/pgdata",
            text,
            "undo must cover a volume first written by the hardened version",
        )

    def test_page_undo_reads_the_folder_before_stopping(self):
        text = page_text()
        undo = section_after(text, "## Undo") or section_after(text, "## Rollback")
        self.assertTrue(undo, "the operation page must describe how to undo")
        folder_at = undo.find("show data_directory")
        scale_at = undo.lower().find("scale")
        self.assertGreaterEqual(folder_at, 0, "undo must ask which data folder is in use")
        self.assertGreaterEqual(scale_at, 0, "undo must stop the services")
        self.assertLess(
            folder_at,
            scale_at,
            "undo must read the data folder while the database is still running",
        )

    def test_page_undo_sets_the_nested_folder_for_the_previous_release(self):
        text = page_text()
        undo = section_after(text, "## Undo") or section_after(text, "## Rollback")
        self.assertRegex(
            undo,
            r"kubectl[^\n]*set env[^\n]*PGDATA=/var/lib/postgresql/data/pgdata",
            "undo must give the command that points the previous release at the nested folder",
        )

    def test_page_undo_applies_the_previous_release_without_starting_the_database(self):
        text = page_text()
        undo = section_after(text, "## Undo") or section_after(text, "## Rollback")
        self.assertTrue(undo, "the operation page must describe how to undo")
        lowered = undo.lower()
        apply_at = lowered.find("kubectl apply")
        set_at = undo.find("kubectl -n notaire set env deploy/postgres PGDATA=")
        start_at = -1
        for marker in ("--replicas=1", "replicas: 1", "replicas=1"):
            found = lowered.find(marker, set_at if set_at >= 0 else 0)
            if found >= 0 and (start_at < 0 or found < start_at):
                start_at = found
        self.assertGreaterEqual(
            apply_at,
            0,
            "undo must give the command that applies the previous overlay",
        )
        self.assertGreaterEqual(
            set_at,
            0,
            "undo must give the command that points the previous release at the nested folder",
        )
        apply_window = lowered[max(0, apply_at - 1200) : apply_at + 120]
        self.assertTrue(
            "without starting" in apply_window
            or "replicas=0" in apply_window
            or "replicas: 0" in apply_window
            or '["replicas"] = 0' in apply_window
            or "replicas\"] = 0" in apply_window,
            "the previous overlay must be applied without starting the database: "
            + apply_window,
        )
        self.assertLess(
            apply_at,
            set_at,
            "apply must keep the database stopped until the nested folder is set: "
            + undo,
        )
        self.assertGreaterEqual(
            start_at,
            0,
            "undo must start the previous database only after the nested folder is set",
        )
        self.assertLess(
            set_at,
            start_at,
            "the previous database must not start before the nested folder is kept: "
            + undo,
        )

    def test_page_undo_render_path_of_the_previous_release_exists(self):
        text = page_text()
        undo = section_after(text, "## Undo") or section_after(text, "## Rollback")
        self.assertTrue(undo, "the operation page must describe how to undo")
        match = re.search(r"kustomize build\s+(\S+)", undo)
        self.assertTrue(match, "undo must render the previous overlay")
        render_rel = match.group(1)
        written = INFRA / render_rel
        colocated = re.search(
            r'git --git-dir="\$\(git rev-parse --git-path modules/infra\)" archive\s+(\S+)\s+deploy/kustomize\s*\|\s*tar -x -C\s+(\S+)',
            undo,
        )
        standalone = re.search(
            r"(?m)^git archive\s+(\S+)\s+deploy/kustomize\s*\|\s*tar -x -C\s+(\S+)",
            undo,
        )
        obtain = colocated if ADOPTER_CHECKOUT else standalone
        self.assertTrue(
            written.is_dir()
            or (
                obtain
                and render_rel
                == f"{obtain.group(2)}/deploy/kustomize/overlays/staging"
            ),
            "the undo render path is missing: " + render_rel,
        )
        self.assertIn(
            "infra-v1.1.2",
            undo,
            "undo must name the previous release",
        )
        self.assertTrue(
            colocated,
            "undo must obtain the previous release from the infrastructure repository at the co-located root",
        )
        self.assertTrue(
            standalone,
            "undo must obtain the previous release from the infrastructure repository in a standalone clone",
        )
        self.assertEqual(
            colocated.group(1),
            "infra-v1.1.2",
            "undo must obtain the previous release infra-v1.1.2",
        )
        self.assertEqual(
            standalone.group(1),
            "infra-v1.1.2",
            "undo must obtain the previous release infra-v1.1.2",
        )
        extract_rel = obtain.group(2) if obtain else "previous-release"
        if written.is_dir():
            render_dir = written
        else:
            if ADOPTER_CHECKOUT:
                obtain_cwd = REPO_ROOT
                infra_git = subprocess.run(
                    ["git", "rev-parse", "--git-path", "modules/infra"],
                    cwd=str(obtain_cwd),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    infra_git.returncode,
                    0,
                    "the obtain cannot see the previous release: "
                    + (infra_git.stderr or infra_git.stdout or "").strip(),
                )
                git_dir = infra_git.stdout.strip()
                history_cmd = [
                    "git",
                    "--git-dir",
                    git_dir,
                    "rev-parse",
                    "--verify",
                    "infra-v1.1.2^{commit}",
                ]
                archive_cmd = [
                    "git",
                    "--git-dir",
                    git_dir,
                    "archive",
                    "infra-v1.1.2",
                    "deploy/kustomize",
                ]
            else:
                obtain_cwd = INFRA
                history_cmd = [
                    "git",
                    "rev-parse",
                    "--verify",
                    "infra-v1.1.2^{commit}",
                ]
                archive_cmd = [
                    "git",
                    "archive",
                    "infra-v1.1.2",
                    "deploy/kustomize",
                ]
            history = subprocess.run(
                history_cmd,
                cwd=str(obtain_cwd),
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                history.returncode,
                0,
                "the obtain cannot see the previous release: "
                + (history.stderr or history.stdout or "").strip(),
            )
            work = Path(tempfile.mkdtemp(prefix="nota22-undo-page-"))
            self.addCleanup(shutil.rmtree, work, True)
            extract = work / extract_rel
            extract.mkdir(parents=True)
            archive = subprocess.run(
                archive_cmd,
                cwd=str(obtain_cwd),
                capture_output=True,
            )
            self.assertEqual(
                archive.returncode,
                0,
                "cannot obtain the previous release: "
                + (archive.stderr or b"").decode("utf-8", "replace"),
            )
            unpack = subprocess.run(
                ["tar", "-x", "-C", str(extract)],
                input=archive.stdout,
                capture_output=True,
            )
            self.assertEqual(
                unpack.returncode,
                0,
                unpack.stderr.decode("utf-8", "replace"),
            )
            render_dir = work / render_rel
        self.assertTrue(
            render_dir.is_dir(),
            "the undo render path is missing: " + render_rel,
        )
        docs = staging.kustomize_build(str(render_dir))
        names = {
            (doc.get("metadata") or {}).get("name")
            for doc in docs
            if doc.get("kind") == "Deployment"
        }
        self.assertEqual(
            names,
            {"postgres", "backend", "frontend", "reverse-proxy"},
            "the previous overlay must render the four services",
        )

    def test_page_undo_folder_question_takes_names_from_the_running_database(self):
        text = page_text()
        undo = section_after(text, "## Undo") or section_after(text, "## Rollback")
        folder_lines = [
            line.strip() for line in undo.splitlines() if "show data_directory" in line
        ]
        self.assertTrue(folder_lines, "undo must ask which data folder is in use")
        line = folder_lines[0]
        self.assertTrue(
            "sh -c" in line and "$POSTGRES_USER" in line and "$POSTGRES_DB" in line,
            "the folder question must read POSTGRES_USER and POSTGRES_DB inside the running database",
        )

    def test_page_asks_for_a_verified_copy_before_applying(self):
        text = page_text()
        update = section_after(text, "## Update")
        self.assertTrue(
            update,
            "the operation page must describe the update of a running installation",
        )
        lowered = update.lower()
        apply_at = lowered.find("kubectl apply")
        self.assertGreaterEqual(apply_at, 0, "the update steps must apply the release")
        before = lowered[:apply_at]
        self.assertTrue(
            "eras" in before or "temporary" in before or "lost" in before,
            "the page must say the update erases a database on temporary storage",
        )
        self.assertTrue(
            "copy" in before or "backup" in before or "pg_dump" in before,
            "the page must ask for a copy before anything is applied",
        )
        self.assertTrue(
            "verif" in before,
            "the page must ask for a verified copy before anything is applied",
        )

    def test_page_copy_takes_user_and_database_from_the_running_database(self):
        text = page_text()
        update = section_after(text, "## Update")
        dump_lines = [line.strip() for line in update.splitlines() if "pg_dump" in line]
        self.assertTrue(dump_lines, "the update steps must dump the database")
        line = dump_lines[0]
        env = os.environ.copy()
        env.pop("POSTGRES_USER", None)
        env.pop("POSTGRES_DB", None)
        expanded = subprocess.run(
            ["bash", "-lc", "printf '%s\\n' " + line.split(">", 1)[0].replace("kubectl -n notaire exec deploy/postgres -- ", "", 1)],
            capture_output=True,
            text=True,
            env=env,
        )
        printed = (expanded.stdout or "") + (expanded.stderr or "")
        self.assertNotRegex(
            printed,
            r"pg_dump -U\s+(-d\s+)?$",
            "the copy must not expand unset database names in the operator shell: " + printed,
        )
        self.assertNotIn(
            "pg_dump -U  ",
            printed,
            "the copy must take the user and the database name from the running database: "
            + printed,
        )
        self.assertTrue(
            "sh -c" in line and "$POSTGRES_USER" in line and "$POSTGRES_DB" in line,
            "the copy must read POSTGRES_USER and POSTGRES_DB inside the running database",
        )

    def test_page_matches_the_manifests(self):
        text = page_text()
        docs = render(BASE_DIR)
        deployments = deployments_by_app(docs)
        missing = []
        for service, expected in SERVICES.items():
            if str(expected["user"]) not in text:
                missing.append(f"page does not name user {expected['user']} of {service}")
            if service not in text:
                missing.append(f"page does not name {service}")
            deployment = deployments[service]
            mounts = writable_mounts(deployment)
            if mounts != set(expected["writable"]):
                missing.append(
                    f"manifests {service} writable places {sorted(mounts)} "
                    f"are not {sorted(expected['writable'])}"
                )
            for place in expected["writable"]:
                if place not in text:
                    missing.append(f"page does not name writable place {place} of {service}")
            for place in mounts:
                if place not in text:
                    missing.append(f"page is missing manifest writable place {place}")
        self.assertEqual(missing, [], "\n".join(missing))

    def test_page_shows_the_restrictions_command(self):
        text = page_text()
        self.assertIn("kubectl", text)
        self.assertTrue(
            "/proc/1/status" in text or "securityContext" in text,
            "the page must give the command that shows the restrictions are active",
        )

    def test_page_secret_command_has_every_key(self):
        text = page_text()
        missing = [key for key in secret_keys() if f"--from-literal={key}" not in text]
        self.assertEqual(
            missing,
            [],
            "the page Secret command lacks " + ", ".join(missing),
        )

    def test_page_never_applies_the_placeholder_secret(self):
        pages = {
            "OPERATION.md": OPERATION.read_text(encoding="utf-8"),
            "ENVIRONMENTS.md": ENVIRONMENTS.read_text(encoding="utf-8"),
        }
        problems = []
        piped = re.compile(
            r"kustomize build[^\n]*\|\s*kubectl apply",
            re.I,
        )
        apply_k = re.compile(r"kubectl apply -k\s+\S*overlays", re.I)
        for name, text in pages.items():
            if piped.search(text):
                problems.append(
                    f"{name} pipes a full kustomize build into kubectl apply, "
                    "which overwrites the real Secret with the placeholders"
                )
            if apply_k.search(text):
                problems.append(
                    f"{name} applies the overlay as a whole, "
                    "which includes the placeholder Secret"
                )
        self.assertEqual(problems, [], "\n".join(problems))
