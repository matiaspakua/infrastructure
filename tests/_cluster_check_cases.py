#!/usr/bin/env python3
"""Cluster check with fake kind, kubectl, docker and git (#2641, NOTA-22).

Imported by test_staging_kustomize.py. A missing check is a fail, never a skip.
PASS is 0, FAIL is 1, NOT RUN is 2. The stand-in git does not read the real history.
"""

from __future__ import annotations

import base64
import importlib.util
import inspect
import os
import signal
import stat
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from _layout import INFRA

INFRA = Path(INFRA)
SCRIPT = INFRA / "scripts" / "cluster_check.py"
PASS = 0
FAIL = 1
NOT_RUN = 2
SECRET_MARK = "nota22-secret-must-never-print"


def write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class FakeCluster:
    """Stand-in tools on PATH. The real kustomize stays reachable."""

    def __init__(self, root: Path, **flags):
        self.root = root
        self.bin = root / "bin"
        self.log = root / "calls.log"
        self.state = root / "state"
        self.user_kube = root / "user-kubeconfig"
        self.bin.mkdir()
        self.state.mkdir()
        self.log.write_text("", encoding="utf-8")
        self.user_kube.write_text("user-context-must-not-be-read\n", encoding="utf-8")
        self.flags = {
            "not_ready": flags.get("not_ready", ""),
            "restart": flags.get("restart", ""),
            "refused": flags.get("refused", ""),
            "delete_fails": "1" if flags.get("delete_fails") else "",
            "hold": "1" if flags.get("hold") else "",
            "missing_previous": "1" if flags.get("missing_previous") else "",
        }
        self._write_tools()

    def _write_tools(self) -> None:
        common = textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import os, sys, time
            from pathlib import Path
            LOG = Path({str(self.log)!r})
            STATE = Path({str(self.state)!r})
            USER_KUBE = {str(self.user_kube)!r}
            FLAGS = {self.flags!r}
            SECRET_MARK = {SECRET_MARK!r}

            def record(kind):
                kube = os.environ.get("KUBECONFIG", "")
                with LOG.open("a", encoding="utf-8") as handle:
                    handle.write(kind + " KUBECONFIG=" + kube + " " + " ".join(sys.argv[1:]) + "\\n")
                if kube == USER_KUBE or (kube == "" and os.environ.get("FAKE_EXPECT_OWN_KUBE") == "1"):
                    (STATE / "used-user-context").write_text(kube or "default", encoding="utf-8")
            """
        )
        write_executable(
            self.bin / "kind",
            common
            + textwrap.dedent(
                """\
                record("kind")
                args = sys.argv[1:]
                cluster = STATE / "cluster"
                if args[:2] == ["create", "cluster"]:
                    name = "kind"
                    if "--name" in args:
                        name = args[args.index("--name") + 1]
                    cluster.write_text(name, encoding="utf-8")
                    if FLAGS["hold"]:
                        (STATE / "holding").write_text("1", encoding="utf-8")
                        time.sleep(30)
                    sys.exit(0)
                if args[:2] == ["delete", "cluster"]:
                    if FLAGS["delete_fails"]:
                        sys.stderr.write("could not delete cluster\\n")
                        sys.exit(1)
                    if cluster.exists():
                        cluster.unlink()
                    sys.exit(0)
                if args[:2] == ["get", "clusters"]:
                    if cluster.exists():
                        sys.stdout.write(cluster.read_text(encoding="utf-8"))
                    sys.exit(0)
                sys.exit(0)
                """
            ),
        )
        write_executable(
            self.bin / "docker",
            common
            + textwrap.dedent(
                """\
                record("docker")
                sys.exit(0)
                """
            ),
        )
        write_executable(
            self.bin / "kubectl",
            common
            + textwrap.dedent(
                """\
                record("kubectl")
                args = sys.argv[1:]
                joined = " ".join(args)
                stdin = ""
                if not sys.stdin.isatty():
                    stdin = sys.stdin.read()
                    if stdin:
                        (STATE / "apply-stdin").write_text(stdin, encoding="utf-8")
                        if SECRET_MARK in stdin or "stringData" in stdin or "POSTGRES_PASSWORD" in stdin:
                            (STATE / "secret-seen").write_text("1", encoding="utf-8")
                if "logs" in args:
                    service = FLAGS["refused"] or "backend"
                    if FLAGS["refused"]:
                        sys.stdout.write(service + " Read-only file system\\n")
                    sys.exit(0)
                if "get" in args and ("pod" in joined or "pods" in joined or "deploy" in joined):
                    not_ready = FLAGS["not_ready"]
                    restart = FLAGS["restart"]
                    ready = "False" if not_ready else "True"
                    restarts = "0"
                    if restart:
                        seen = STATE / "restart-gets"
                        n = int(seen.read_text(encoding="utf-8")) if seen.exists() else 0
                        n += 1
                        seen.write_text(str(n), encoding="utf-8")
                        restarts = str(n)
                    name = not_ready or restart or "backend"
                    sys.stdout.write(
                        '{"items":[{"metadata":{"name":"%s-0","labels":{"app":"%s"}},'
                        '"status":{"phase":"Running","containerStatuses":[{'
                        '"name":"%s","ready":%s,"restartCount":%s,'
                        '"state":{"running":{}}}]}}]}\\n'
                        % (name, name, name, "false" if not_ready else "true", restarts)
                    )
                    sys.exit(0)
                if "wait" in args or "rollout" in args:
                    if FLAGS["not_ready"]:
                        sys.stderr.write(FLAGS["not_ready"] + " is not ready\\n")
                        sys.exit(1)
                    sys.exit(0)
                if "exec" in args:
                    if "/proc/1/status" in joined:
                        sys.stdout.write("Uid:\\t1000\\t1000\\t1000\\t1000\\nCapEff:\\t0000000000000000\\nNoNewPrivs:\\t1\\nSeccomp:\\t2\\n")
                    elif "touch" in joined or "write" in joined:
                        sys.exit(0)
                    sys.exit(0)
                sys.exit(0)
                """
            ),
        )
        write_executable(
            self.bin / "git",
            textwrap.dedent(
                f"""\
                #!/usr/bin/env python3
                import sys
                from pathlib import Path
                LOG = Path({str(self.log)!r})
                FLAGS = {self.flags!r}
                PREVIOUS = "infra-v1.1.2"
                args = sys.argv[1:]
                with LOG.open("a", encoding="utf-8") as handle:
                    handle.write("git " + " ".join(args) + "\\n")
                if args[:2] == ["rev-parse", "--verify"]:
                    spec = args[2] if len(args) > 2 else ""
                    if FLAGS["missing_previous"] or PREVIOUS not in spec:
                        sys.stderr.write("Needed a single revision\\n")
                        sys.exit(1)
                    sys.stdout.write("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\n")
                    sys.exit(0)
                sys.stderr.write("stand-in git does not run " + " ".join(args) + "\\n")
                sys.exit(1)
                """
            ),
        )

    def env(self, extra: dict | None = None, hide: tuple[str, ...] = ()) -> dict:
        env = os.environ.copy()
        path = [str(self.bin)]
        for item in env.get("PATH", "").split(os.pathsep):
            name = Path(item).name
            if name:
                path.append(item)
        env["PATH"] = os.pathsep.join(path)
        if hide:
            kept = []
            for item in env["PATH"].split(os.pathsep):
                if any((Path(item) / tool).exists() and tool in hide for tool in hide):
                    # Drop directories that provide a hidden tool, except our fake bin
                    # after we also remove the fake itself below.
                    if Path(item) == self.bin:
                        kept.append(item)
                    continue
                kept.append(item)
            env["PATH"] = os.pathsep.join(kept)
            for tool in hide:
                fake = self.bin / tool
                if fake.exists():
                    fake.unlink()
        env["KUBECONFIG"] = str(self.user_kube)
        env["FAKE_EXPECT_OWN_KUBE"] = "1"
        env["BACKEND_IMAGE"] = "notaire-backend:local"
        env["FRONTEND_IMAGE"] = "notaire-frontend:local"
        env["TMPDIR"] = str(self.root / "tmp")
        Path(env["TMPDIR"]).mkdir(exist_ok=True)
        if extra:
            env.update(extra)
        return env

    def calls(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def used_user_context(self) -> bool:
        return (self.state / "used-user-context").is_file()

    def cluster_name(self) -> str | None:
        path = self.state / "cluster"
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
        return None


def require_script() -> None:
    if not SCRIPT.is_file():
        raise AssertionError(
            "cluster check does not exist: scripts/cluster_check.py"
        )


def run_check(harness: FakeCluster, extra_args: list[str] | None = None, hide=(), timeout=20):
    require_script()
    command = ["python3", str(SCRIPT), "--quiet-minutes", "0"]
    if extra_args:
        command.extend(extra_args)
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=harness.env(hide=hide),
        cwd=str(INFRA),
    )


class ClusterCheckCaseTest(unittest.TestCase):
    """Scenario 11: FAIL names the service; no cluster is NOT RUN, never PASS."""

    def test_service_not_ready_is_a_named_fail(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp), not_ready="backend")
            result = run_check(harness)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, FAIL, output)
            self.assertIn("FAIL", output)
            self.assertIn("backend", output)
            self.assertNotIn("PASS", output)

    def test_missing_previous_release_is_not_run(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp), missing_previous=True)
            result = run_check(harness)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, NOT_RUN, output)
            self.assertRegex(output, r"NOT RUN:")
            self.assertIn("previous release", output)
            self.assertIn("infra-v1.1.2", output)
            self.assertNotIn("PASS", output)
            self.assertNotEqual(result.returncode, PASS)
            self.assertNotEqual(result.returncode, FAIL)
            self.assertIsNone(
                harness.cluster_name(),
                "a missing previous release must not start a cluster: " + output,
            )

    def test_restart_is_a_named_fail(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp), restart="frontend")
            result = run_check(harness)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, FAIL, output)
            self.assertIn("FAIL", output)
            self.assertIn("frontend", output)
            self.assertNotIn("PASS", output)

    def test_refused_write_is_a_named_fail(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp), refused="reverse-proxy")
            result = run_check(harness)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, FAIL, output)
            self.assertIn("FAIL", output)
            self.assertIn("reverse-proxy", output)
            self.assertNotIn("PASS", output)

    def test_no_cluster_is_not_run(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp))
            result = run_check(harness, hide=("kind",))
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, NOT_RUN, output)
            self.assertRegex(output, r"NOT RUN:")
            self.assertNotIn("PASS", output)
            self.assertNotEqual(result.returncode, PASS)
            self.assertNotEqual(result.returncode, FAIL)

    def test_cluster_is_removed_on_every_ending(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp), not_ready="postgres")
            result = run_check(harness)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, FAIL, output)
            self.assertIn("delete cluster", harness.calls())
            self.assertIsNone(harness.cluster_name(), "cluster left after FAIL: " + output)

        with tempfile.TemporaryDirectory(prefix="nota22-signal-") as tmp:
            harness = FakeCluster(Path(tmp), hold=True)
            require_script()
            process = subprocess.Popen(
                ["python3", str(SCRIPT), "--quiet-minutes", "0"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=harness.env(),
                cwd=str(INFRA),
            )
            deadline = time.time() + 10
            while time.time() < deadline and "kind create cluster" not in harness.calls():
                time.sleep(0.05)
            process.send_signal(signal.SIGTERM)
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                self.fail("cluster check ignored SIGTERM")
            self.assertIn("delete cluster", harness.calls())
            self.assertIsNone(harness.cluster_name(), "cluster left after SIGTERM")

    def test_cluster_left_behind_is_a_fail(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp), delete_fails=True)
            result = run_check(harness)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, FAIL, output)
            name = harness.cluster_name() or "cluster"
            self.assertIn("FAIL", output)
            self.assertTrue(
                name in output or "cluster" in output.lower(),
                "a cluster that cannot be removed must be named: " + output,
            )
            self.assertNotIn("PASS", output)

    def test_user_context_is_never_used(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp), not_ready="backend")
            result = run_check(harness)
            output = result.stdout + result.stderr
            self.assertFalse(
                harness.used_user_context(),
                "the check read the user's kubeconfig: " + harness.calls(),
            )
            self.assertIn("KUBECONFIG=", harness.calls())
            self.assertNotIn(str(harness.user_kube), harness.calls())
            self.assertNotEqual(result.returncode, PASS, output)

    def test_secret_is_never_printed(self):
        with tempfile.TemporaryDirectory(prefix="nota22-check-") as tmp:
            harness = FakeCluster(Path(tmp), not_ready="backend")
            result = run_check(harness)
            output = result.stdout + result.stderr
            stdin_path = harness.state / "apply-stdin"
            self.assertTrue(
                stdin_path.is_file(),
                "the check must create the throwaway Secret on standard input",
            )
            stdin = stdin_path.read_text(encoding="utf-8")
            self.assertNotIn("PLACEHOLDER_SET_AT_APPLY_TIME", stdin)
            for line in stdin.splitlines():
                if ":" not in line:
                    continue
                value = line.split(":", 1)[1].strip().strip("\"'")
                if len(value) >= 8:
                    self.assertNotIn(value, output, "a Secret value was printed")
            self.assertNotIn(SECRET_MARK, output)
            self.assertNotEqual(result.returncode, PASS, output)


def load_check():
    require_script()
    spec = importlib.util.spec_from_file_location("cluster_check", SCRIPT)
    if spec is None or spec.loader is None:
        raise AssertionError("cluster check cannot be imported: scripts/cluster_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def completed(code: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["kubectl"], code, stdout, stderr)


class ClusterCheckReviewTest(unittest.TestCase):
    """Review findings: lasting volume, unread query, deadline, undo, inspect."""

    def test_lasting_run_uses_a_volume_that_survives_pod_deletion(self):
        module = load_check()
        docs = [
            {
                "kind": "Deployment",
                "metadata": {"name": "postgres", "labels": {"app": "postgres"}},
                "spec": {
                    "template": {
                        "spec": {
                            "volumes": [
                                {"name": "postgres-data", "emptyDir": {}},
                                {"name": "postgres-socket", "emptyDir": {}},
                            ]
                        }
                    }
                },
            }
        ]
        self.assertTrue(
            hasattr(module.Check, "with_lasting_volume"),
            "lasting runs must replace temporary storage with a volume that survives pod deletion",
        )
        lasting = module.Check(0).with_lasting_volume(docs)
        volumes = lasting[0]["spec"]["template"]["spec"]["volumes"]
        data = next(volume for volume in volumes if volume.get("name") == "postgres-data")
        self.assertNotIn(
            "emptyDir",
            data,
            "the lasting run still uses temporary storage",
        )
        source = inspect.getsource(module.Check.run_lasting)
        self.assertIn(
            "lasting=True",
            source,
            "the lasting run must apply the volume that survives pod deletion",
        )
        apply_source = inspect.getsource(module.Check.apply_release)
        self.assertIn(
            "with_lasting_volume",
            apply_source,
            "the lasting apply must replace temporary storage",
        )

    def test_refused_query_is_not_taken_as_unchanged_rows(self):
        module = load_check()
        check = module.Check(0)
        check.exec_in = lambda namespace, service, argv: completed(1, "", "refused")
        with self.assertRaises(Exception):
            check.counts("notaire")

    def test_last_service_ready_after_the_deadline_is_a_fail(self):
        module = load_check()
        check = module.Check(0)
        now = {"t": 0.0}

        def fake_time():
            return now["t"]

        def fake_kubectl(args, stdin=None, timeout=120):
            if "wait" in args or "rollout" in args:
                now["t"] += 200
                return completed(0)
            return completed(0)

        check.kubectl = fake_kubectl
        with patch.object(module.time, "time", fake_time):
            problem = check.wait_ready("notaire")
        self.assertIsNotNone(
            problem,
            "the four services must share one 10-minute deadline",
        )

    def test_undo_reads_the_folder_before_stopping_and_sets_the_nested_folder(self):
        module = load_check()
        check = module.Check(0)
        calls: list[str] = []

        def fake_extract():
            return module.STAGING

        def fake_apply(namespace, overlay, lasting=False, pgdata=None):
            mark = "apply lasting" if lasting else "apply"
            if pgdata:
                mark += " PGDATA=" + pgdata
            calls.append(mark)
            return None

        def fake_wait(namespace):
            calls.append("wait")
            return None

        def fake_counts(namespace):
            calls.append("counts")
            return "t=1", "h"

        def fake_sql(namespace, statement):
            calls.append("sql " + statement)
            return "/var/lib/postgresql/data/pgdata"

        def fake_kubectl(args, stdin=None, timeout=120):
            calls.append("kubectl " + " ".join(args))
            return completed(0)

        def fake_scale(namespace, replicas):
            calls.append(f"scale {replicas}")

        check.extract_previous = fake_extract
        check.apply_release = fake_apply
        check.wait_ready = fake_wait
        check.counts = fake_counts
        check.sql = fake_sql
        check.kubectl = fake_kubectl
        check.scale = fake_scale
        code = check.run_lasting("notaire-r3", "hardened")
        self.assertEqual(code, module.PASS, calls)
        folder_at = next(
            (index for index, item in enumerate(calls) if "data_directory" in item),
            -1,
        )
        stop_at = next(
            (index for index, item in enumerate(calls) if item == "scale 0"),
            -1,
        )
        self.assertGreaterEqual(folder_at, 0, "undo must read the data folder: " + str(calls))
        self.assertGreaterEqual(stop_at, 0, "undo must stop the services: " + str(calls))
        self.assertLess(
            folder_at,
            stop_at,
            "undo must read the data folder while the database is still running: "
            + str(calls),
        )
        self.assertTrue(
            any("PGDATA=/var/lib/postgresql/data/pgdata" in item for item in calls),
            "undo must set the nested folder for the previous release: " + str(calls),
        )

    def test_undo_sets_the_nested_folder_before_the_previous_database_starts(self):
        module = load_check()
        check = module.Check(0)
        calls: list[str] = []

        def fake_extract():
            return module.STAGING

        def fake_apply(namespace, overlay, lasting=False, pgdata=None):
            mark = "apply"
            if lasting:
                mark += " lasting"
            if pgdata:
                mark += " PGDATA=" + pgdata
            calls.append(mark)
            return None

        def fake_wait(namespace):
            calls.append("wait")
            return None

        def fake_counts(namespace):
            calls.append("counts")
            return "t=1", "h"

        def fake_sql(namespace, statement):
            calls.append("sql " + statement)
            return "/var/lib/postgresql/data/pgdata"

        def fake_kubectl(args, stdin=None, timeout=120):
            calls.append("kubectl " + " ".join(args))
            return completed(0)

        def fake_scale(namespace, replicas):
            calls.append(f"scale {replicas}")

        check.extract_previous = fake_extract
        check.apply_release = fake_apply
        check.wait_ready = fake_wait
        check.counts = fake_counts
        check.sql = fake_sql
        check.kubectl = fake_kubectl
        check.scale = fake_scale
        code = check.run_lasting("notaire-r3", "hardened")
        self.assertEqual(code, module.PASS, calls)
        stop_at = next(
            (index for index, item in enumerate(calls) if item == "scale 0"),
            -1,
        )
        set_at = next(
            (
                index
                for index, item in enumerate(calls)
                if "PGDATA=/var/lib/postgresql/data/pgdata" in item
            ),
            -1,
        )
        undo_apply_at = max(
            (index for index, item in enumerate(calls) if item.startswith("apply")),
            default=-1,
        )
        self.assertGreaterEqual(stop_at, 0, "undo must stop the services: " + str(calls))
        self.assertGreaterEqual(
            set_at,
            0,
            "undo must set the nested folder before the previous database starts: "
            + str(calls),
        )
        self.assertGreaterEqual(undo_apply_at, 0, "undo must apply the previous release: " + str(calls))
        self.assertLess(
            stop_at,
            set_at,
            "undo must set the nested folder while the services are stopped: " + str(calls),
        )
        self.assertLessEqual(
            set_at,
            undo_apply_at,
            "apply must not happen before the nested folder is set: " + str(calls),
        )
        docs = check.with_pgdata(
            [
                {
                    "kind": "Deployment",
                    "metadata": {"name": "postgres"},
                    "spec": {
                        "template": {
                            "spec": {"containers": [{"name": "postgres", "env": []}]}
                        }
                    },
                }
            ],
            "/var/lib/postgresql/data/pgdata",
        )
        env = docs[0]["spec"]["template"]["spec"]["containers"][0]["env"]
        self.assertIn(
            {"name": "PGDATA", "value": "/var/lib/postgresql/data/pgdata"},
            env,
            "the previous release must start with the nested folder already set",
        )

    def test_missing_privilege_and_filter_fields_are_a_fail(self):
        module = load_check()
        check = module.Check(0)

        def fake_exec(namespace, service, argv):
            if argv[:2] == ["cat", "/proc/1/status"]:
                uid = module.SERVICES[service]["user"]
                text = f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\nCapEff:\t0000000000000000\n"
                return completed(0, text)
            if argv and argv[0] == "touch":
                path = argv[1] if len(argv) > 1 else ""
                if path == module.SERVICES[service]["outside"]:
                    return completed(1, "", "Read-only file system")
                return completed(0)
            return completed(0)

        check.exec_in = fake_exec
        problem = check.inspect_restrictions("notaire")
        self.assertIsNotNone(
            problem,
            "a status without NoNewPrivs and Seccomp must not pass inspection",
        )

    def test_missing_capability_field_is_a_fail(self):
        module = load_check()
        check = module.Check(0)

        def fake_exec(namespace, service, argv):
            if argv[:2] == ["cat", "/proc/1/status"]:
                uid = module.SERVICES[service]["user"]
                text = (
                    f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
                    "NoNewPrivs:\t1\n"
                    "Seccomp:\t2\n"
                )
                return completed(0, text)
            if argv and argv[0] == "touch":
                path = argv[1] if len(argv) > 1 else ""
                if path == module.SERVICES[service]["outside"]:
                    return completed(1, "", "Read-only file system")
                return completed(0)
            return completed(0)

        check.exec_in = fake_exec
        problem = check.inspect_restrictions("notaire")
        self.assertIsNotNone(
            problem,
            "a status without the capability field must not pass inspection",
        )

    def test_empty_pod_list_after_ready_is_a_fail(self):
        module = load_check()
        check = module.Check(0)
        check.pods = lambda namespace: []
        problem = check.inspect_pods("notaire")
        self.assertIsNotNone(
            problem,
            "an empty pod list after readiness must not pass inspection",
        )

    def test_unreadable_pod_list_after_ready_is_a_fail(self):
        module = load_check()
        check = module.Check(0)
        check.kubectl = lambda args, stdin=None, timeout=120: completed(1, "", "unreadable")
        problem = check.inspect_pods("notaire")
        self.assertIsNotNone(
            problem,
            "an unreadable pod list after readiness must not pass inspection",
        )


class ClusterCheckSecretTest(unittest.TestCase):
    """Throwaway Secret: MFA key format, and one Secret reused on a lasting volume."""

    def test_mfa_encryption_key_is_standard_base64_of_32_bytes(self):
        module = load_check()
        secret = module.Check(0).make_secret("notaire")
        key = secret["stringData"]["NOTAIRE_MFA_ENCRYPTION_KEY"]
        try:
            raw = base64.b64decode(key, validate=True)
        except Exception as error:
            self.fail(
                "NOTAIRE_MFA_ENCRYPTION_KEY must be standard Base64 of 32 bytes: "
                + str(error)
            )
        self.assertEqual(
            len(raw),
            32,
            "NOTAIRE_MFA_ENCRYPTION_KEY must decode to 32 bytes, got " + str(len(raw)),
        )
        self.assertEqual(
            key,
            base64.b64encode(raw).decode("ascii"),
            "NOTAIRE_MFA_ENCRYPTION_KEY must be standard Base64, not URL-safe",
        )

    def test_second_apply_on_the_same_namespace_reuses_the_secret(self):
        module = load_check()
        check = module.Check(0)
        applied: list[str] = []

        def fake_kubectl(args, stdin=None, timeout=120):
            if stdin and "POSTGRES_PASSWORD" in stdin:
                applied.append(stdin)
            return completed(0)

        check.kubectl = fake_kubectl
        check.render = lambda overlay: []
        check.rewrite_images = lambda docs: docs
        check.without_placeholder = lambda docs: docs
        check.apply_docs = lambda docs: completed(0)

        first = check.apply_release("notaire-r2", module.STAGING, lasting=True)
        second = check.apply_release("notaire-r2", module.STAGING, lasting=True)
        self.assertIsNone(first, first)
        self.assertIsNone(second, second)
        self.assertEqual(len(applied), 2, "each apply must send the Secret")
        self.assertEqual(
            applied[0],
            applied[1],
            "the second apply on the same namespace must reuse the Secret; "
            "the volume keeps the first database password",
        )

        other: list[str] = []

        def fake_kubectl_other(args, stdin=None, timeout=120):
            if stdin and "POSTGRES_PASSWORD" in stdin:
                other.append(stdin)
            return completed(0)

        check.kubectl = fake_kubectl_other
        third = check.apply_release("notaire-r3", module.STAGING, lasting=True)
        self.assertIsNone(third, third)
        self.assertEqual(len(other), 1)
        self.assertNotEqual(
            applied[0],
            other[0],
            "a different namespace keeps its own Secret",
        )


def _ready_pod(service: str, restarts: int) -> dict:
    return {
        "metadata": {"name": service + "-0", "labels": {"app": service}},
        "status": {
            "phase": "Running",
            "containerStatuses": [
                {
                    "name": service,
                    "ready": True,
                    "restartCount": restarts,
                }
            ],
        },
    }


class ClusterCheckReadyTest(unittest.TestCase):
    """Real-cluster faults: restarts, rollout wait, and the saved person id."""

    def test_restart_before_ready_is_a_note_and_after_ready_is_a_fail(self):
        module = load_check()
        check = module.Check(0)
        counts = {"backend": 1}
        notes: list[str] = []

        def fake_pods(namespace):
            return [_ready_pod("backend", counts["backend"])]

        def fake_kubectl(args, stdin=None, timeout=120):
            return completed(0)

        check.pods = fake_pods
        check.kubectl = fake_kubectl
        check.say = lambda text: notes.append(text)

        problem = check.wait_ready("notaire")
        self.assertIsNone(problem, problem)
        problem = check.inspect_pods("notaire")
        self.assertIsNone(
            problem,
            "a restart before the four services are ready must not fail: " + str(problem),
        )
        self.assertTrue(
            any("NOTE" in text and "backend" in text for text in notes),
            "a restart before ready must print a NOTE: " + str(notes),
        )

        problem = check.inspect_pods("notaire")
        self.assertIsNone(problem, "an unchanged restart count after ready must pass")

        counts["backend"] = 2
        problem = check.inspect_pods("notaire")
        self.assertIsNotNone(
            problem,
            "a restart after the four services are ready must fail",
        )
        self.assertEqual(problem[0], "backend")

    def test_wait_ready_succeeds_when_no_pod_exists_yet(self):
        module = load_check()
        check = module.Check(0)

        def fake_kubectl(args, stdin=None, timeout=120):
            if "wait" in args:
                return completed(1, "", "error: no matching resources found")
            return completed(0)

        check.kubectl = fake_kubectl
        check.pods = lambda namespace: []
        problem = check.wait_ready("notaire")
        self.assertIsNone(
            problem,
            "wait_ready must not fail when the pods are not listed yet: " + str(problem),
        )

    def test_wait_ready_uses_rollout_status_during_an_update(self):
        module = load_check()
        check = module.Check(0)
        calls: list[list[str]] = []

        def fake_kubectl(args, stdin=None, timeout=120):
            calls.append(list(args))
            if "wait" in args and "pod" in args:
                return completed(
                    1,
                    "",
                    "timed out waiting for the condition on pods/postgres-old",
                )
            return completed(0)

        check.kubectl = fake_kubectl
        check.pods = lambda namespace: []
        problem = check.wait_ready("notaire")
        self.assertIsNone(
            problem,
            "a terminating pod must not make wait_ready fail: " + str(problem),
        )
        joined = [" ".join(args) for args in calls]
        self.assertTrue(
            any("rollout" in item and "status" in item for item in joined),
            "wait_ready must use rollout status: " + str(joined),
        )
        self.assertFalse(
            any("wait" in args and "pod" in args for args in calls),
            "wait_ready must not wait on pods, which match a pod that is going away: "
            + str(joined),
        )

    def test_saved_person_id_is_read_from_personId(self):
        module = load_check()
        check = module.Check(0)
        check._admin_user = "admin"
        check._admin_password = "secret-password"

        def fake_http(url, data=None, headers=None, method="GET"):
            if url.endswith("/"):
                return 200, b"ok", {}
            if url.endswith("/api/v1/users/login"):
                return 200, b'{"token":"t"}', {}
            if url.endswith("/api/v1/people") and method == "POST":
                return 201, b'{"personId": 22}', {}
            if url.endswith("/api/v1/people/22"):
                return 200, b'{"personId": 22}', {}
            if "index-book" in url:
                return 200, b"%PDF-1.4", {"Content-Type": "application/pdf"}
            if url.endswith("/actuator/health"):
                return 200, b"ok", {}
            if url.endswith("/actuator/prometheus"):
                return 404, b"", {}
            return 500, b"", {}

        check.proxy_url = lambda namespace: ("http://127.0.0.1:9", None)
        check.http = fake_http
        problem = check.user_path("notaire")
        self.assertIsNone(
            problem,
            "the saved person id is personId: " + str(problem),
        )
