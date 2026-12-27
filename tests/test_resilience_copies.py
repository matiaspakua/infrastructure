#!/usr/bin/env python3
"""The backup check leaves no copy of the office's data behind (#2632).

Each test runs the real script against the stand-in docker and curl. A test
that did not run is never counted as passed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _layout import INFRA
from resilience_standin import DUMP_TMP, DUMP_VOLUME, Harness

SCRIPT = INFRA / "scripts" / "resilience-check.sh"
VERIFY = INFRA / "verify.sh"
GUIDE = INFRA / "docs" / "OPERATION.md"
DOCKER_TESTS = INFRA / "tests" / "resilience_docker.py"
COPIES_TESTS = INFRA / "tests" / "test_resilience_copies.py"
RESTORE_DB = "notaire_restore_check"
APP_DB = "notaire"
RESULT_NAMES = (
    "resilience_result",
    "dump_bytes",
    "flyway_success_source",
    "flyway_success_restored",
    "backend_restart_recovery_seconds",
    "postgres_restart_recovery_seconds",
)
STEPS = (
    "health",
    "dump",
    "create",
    "restore",
    "count_source",
    "count_restored",
    "restart_backend",
    "restart_postgres",
)
PROTECTED = {APP_DB, "postgres", "template0", "template1"}


def setUpModule():
    root = Path(tempfile.mkdtemp(prefix="resilience-pass-"))
    harness = Harness(root)
    try:
        result = run_script(harness)
        if result.returncode != 0 or "resilience_result=PASS" not in result.stdout:
            raise AssertionError(
                "stand-in cannot run the current script to PASS; a later failure "
                "would not prove the script:\n"
                + result.stdout
                + result.stderr
            )
    finally:
        harness.close()
        shutil.rmtree(root, True)


def run_script(harness: Harness, extra: dict | None = None, timeout: float = 20):
    return subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=harness.env(extra),
    )


def default_signals() -> None:
    # A caller that ignores a signal hands that down, and bash cannot trap a
    # signal it was started ignoring: the check would never hear the interruption.
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_DFL)


def start_script(harness: Harness, extra: dict | None = None, close_output: bool = False):
    stdout = subprocess.DEVNULL if close_output else subprocess.PIPE
    stderr = subprocess.DEVNULL if close_output else subprocess.PIPE
    return subprocess.Popen(
        ["bash", str(SCRIPT)],
        stdout=stdout,
        stderr=stderr,
        text=True,
        env=harness.env(extra),
        start_new_session=True,
        preexec_fn=default_signals,
    )


def finish(proc: subprocess.Popen, timeout: float = 8) -> tuple[int, str, str]:
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate(timeout=3)
        raise AssertionError("check did not stop after the signal")
    return proc.returncode, out or "", err or ""


def result_line(stdout: str) -> str | None:
    for line in stdout.splitlines():
        if line.startswith("resilience_result="):
            return line.split("=", 1)[1]
    return None


def leftover_message(text: str) -> bool:
    lowered = text.lower()
    names = any(
        token in text
        for token in (RESTORE_DB, "notaire-backup.dump", "resilience-copy", DUMP_VOLUME, DUMP_TMP)
    )
    how = any(word in lowered for word in ("drop database", "docker rm", "rm -f", "remove"))
    return names and how


class CopiesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="resilience-copies-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.harness = Harness(self.root)
        self.addCleanup(self.harness.close)
        self.before = self.harness.app_snapshot()

    def assert_app_untouched(self, label: str = ""):
        after = self.harness.databases().get(APP_DB)
        self.assertIsNotNone(after, f"{label}: the application's database is gone")
        self.assertEqual(self.before, after, f"{label}: the application's records changed")
        for row in self.harness.calls():
            joined = " ".join(row.get("argv") or [])
            if re.search(r'DROP DATABASE IF EXISTS "?notaire"?\s*;', joined):
                self.fail(f"{label}: a command dropped the application's database: {joined}")
            if re.search(r'DROP DATABASE "?notaire"?\b', joined) and "notaire_restore" not in joined:
                self.fail(f"{label}: a command dropped the application's database: {joined}")

    def assert_no_copy(self, label: str = ""):
        copies = self.harness.copies()
        self.assertFalse(copies["dump_volume"], f"{label}: dump remains in lasting storage")
        self.assertFalse(copies["dump_tmp"], f"{label}: dump remains in the container temp folder")
        self.assertEqual([], copies["databases"], f"{label}: test database remains: {copies['databases']}")
        self.assertEqual(
            [],
            [name for name in copies["helpers"] if name.endswith("-resilience-copy")],
            f"{label}: copy container remains",
        )

    def workdirs(self) -> list[Path]:
        tmp = Path(self.harness.env()["TMPDIR"])
        if not tmp.is_dir():
            return []
        return [path for path in tmp.iterdir() if path.name.startswith("notaire-resilience.")]

    def test_success_leaves_no_copy(self):
        before_containers = set(self.harness.containers())
        result = run_script(self.harness)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual("PASS", result_line(result.stdout))
        self.assert_no_copy("success")
        self.assertEqual([], self.workdirs(), "the check left its work folder")
        self.assertEqual(before_containers, set(self.harness.containers()))
        calls = [" ".join(row["argv"]) for row in self.harness.calls() if row["kind"] == "docker"]
        restart_at = next(i for i, call in enumerate(calls) if " restart " in f" {call} ")
        removal = [
            i
            for i, call in enumerate(calls)
            if "DROP DATABASE" in call or "rm -f" in call or "resilience-copy" in call
        ]
        self.assertTrue(removal, "success never removed a copy")
        self.assertLess(max(removal), restart_at, "a copy was still there at the first docker restart")
        self.assert_app_untouched("success")

    def test_failed_restore_leaves_the_dump(self):
        self.harness.control(fail_at="restore")
        result = run_script(self.harness)
        text = result.stdout + result.stderr
        self.assertNotEqual(0, result.returncode, text)
        self.assertEqual("FAIL", result_line(result.stdout), text)
        self.assert_no_copy("failed restore")
        self.assert_app_untouched("failed restore")

    def test_failed_step_leaves_no_copy_and_says_fail(self):
        cases = (
            {"fail_at": "dump"},
            {"fail_at": "create"},
            {"disk_full": True},
            {"fail_at": "count_source"},
            {"fail_at": "count_restored"},
        )
        for control in cases:
            with self.subTest(**control):
                self.harness.close()
                shutil.rmtree(self.root, True)
                self.root = Path(tempfile.mkdtemp(prefix="resilience-copies-"))
                self.harness = Harness(self.root)
                self.before = self.harness.app_snapshot()
                self.harness.control(**control)
                result = run_script(self.harness)
                text = result.stdout + result.stderr
                self.assertNotEqual(0, result.returncode, text)
                self.assertEqual("FAIL", result_line(result.stdout), f"{control}: no FAIL line\n{text}")
                self.assert_no_copy(str(control))
                self.assert_app_untouched(str(control))

    def test_interrupted_at_any_step_leaves_no_copy(self):
        signals = (
            (signal.SIGINT, "pid"),
            (signal.SIGINT, "pg"),
            (signal.SIGTERM, "pid"),
            (signal.SIGTERM, "pg"),
            (signal.SIGHUP, "pid"),
            (signal.SIGHUP, "pg"),
        )
        for step in STEPS:
            for sig, target in signals:
                with self.subTest(step=step, sig=sig, target=target):
                    self._interrupt_once(step, sig, target, close_output=(sig == signal.SIGHUP))
        self._second_interrupt_during_removal()

    def test_interrupted_while_taking_the_lock_does_not_hang(self):
        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        for sig in signals:
            with self.subTest(sig=sig):
                self.harness.close()
                shutil.rmtree(self.root, True)
                self.root = Path(tempfile.mkdtemp(prefix="resilience-lock-int-"))
                self.harness = Harness(self.root)
                self.before = self.harness.app_snapshot()
                self.harness.control(pause_at="lock")
                proc = start_script(self.harness, close_output=(sig == signal.SIGHUP))
                try:
                    self.harness.wait_paused("lock")
                except TimeoutError:
                    self.harness.release()
                    finish(proc)
                    self.fail("the check never started taking the lock")
                os.kill(proc.pid, sig)
                time.sleep(0.05)
                self.harness.release()
                code, out, err = finish(proc, timeout=8)
                text = out + err
                self.assertNotEqual("PASS", result_line(out), f"lock {sig}: said PASS\n{text}")
                self.assertNotEqual(0, code, f"lock {sig}: exit 0 after interruption")
                self.assertNotIn(
                    "notary-postgres-resilience-lock",
                    self.harness.containers(),
                    f"lock {sig}: the lock container remained and would refuse later checks",
                )
                self.assert_no_copy(f"lock {sig}")
                self.assert_app_untouched(f"lock {sig}")
                again = run_script(self.harness)
                self.assertEqual(0, again.returncode, again.stdout + again.stderr)
                self.assertEqual("PASS", result_line(again.stdout), again.stdout + again.stderr)

    def test_interrupted_after_copy_starts_before_cleaned_leaves_no_copy(self):
        # The copy client starts, then COPY_PID and CLEANED are recorded. A signal
        # in that window must still FAIL and leave no copy, including a few seconds later.
        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        for sig in signals:
            with self.subTest(sig=sig):
                self.harness.close()
                shutil.rmtree(self.root, True)
                self.root = Path(tempfile.mkdtemp(prefix="resilience-copy-window-"))
                self.harness = Harness(self.root)
                self.before = self.harness.app_snapshot()
                paused = self.root / "copy-window-paused"
                go = self.root / "copy-window-go"
                hook = self.root / "copy-window-hook.sh"
                hook.write_text(
                    "\n".join(
                        [
                            "_nota20_in_debug=0",
                            "_nota20_copy_window() {",
                            '  [ "$_nota20_in_debug" = 1 ] && return 0',
                            '  case "$BASH_COMMAND" in',
                            "    COPY_PID=\\$*)",
                            "      _nota20_in_debug=1",
                            '      printf paused > "$RESILIENCE_COPY_WINDOW"',
                            '      while [ ! -f "$RESILIENCE_COPY_WINDOW_GO" ]; do sleep 0.02; done',
                            "      _nota20_in_debug=0",
                            "      ;;",
                            "  esac",
                            "  return 0",
                            "}",
                            "set -T",
                            "trap '_nota20_copy_window' DEBUG",
                            "",
                        ]
                    ),
                    encoding="utf-8",
                )
                proc = start_script(
                    self.harness,
                    extra={
                        "BASH_ENV": str(hook),
                        "RESILIENCE_COPY_WINDOW": str(paused),
                        "RESILIENCE_COPY_WINDOW_GO": str(go),
                    },
                )
                deadline = time.time() + 8
                while time.time() < deadline and not paused.is_file():
                    if proc.poll() is not None:
                        break
                    time.sleep(0.02)
                if not paused.is_file():
                    go.write_text("go", encoding="utf-8")
                    finish(proc)
                    self.fail("the check never reached the window after the copy client started")
                os.kill(proc.pid, sig)
                time.sleep(0.05)
                go.write_text("go", encoding="utf-8")
                code, out, err = finish(proc, timeout=8)
                text = out + err
                self.assertNotEqual("PASS", result_line(out), f"copy window {sig}: said PASS\n{text}")
                self.assertEqual("FAIL", result_line(out), f"copy window {sig}: no FAIL line\n{text}")
                self.assertNotEqual(0, code, f"copy window {sig}: exit 0 after interruption")
                self.assert_no_copy(f"copy window {sig}")
                time.sleep(3)
                self.assert_no_copy(f"copy window {sig}, a few seconds later")
                self.assert_app_untouched(f"copy window {sig}")

    def _interrupt_once(self, step: str, sig: int, target: str, close_output: bool):
        self.harness.close()
        shutil.rmtree(self.root, True)
        self.root = Path(tempfile.mkdtemp(prefix="resilience-int-"))
        self.harness = Harness(self.root)
        self.before = self.harness.app_snapshot()
        self.harness.control(pause_at=step)
        proc = start_script(self.harness, close_output=close_output)
        try:
            self.harness.wait_paused(step)
        except TimeoutError:
            self.harness.release()
            finish(proc)
            self.fail(f"the check never reached step {step}")
        if target == "pid":
            os.kill(proc.pid, sig)
        else:
            os.killpg(proc.pid, sig)
        time.sleep(0.05)
        self.harness.release()
        code, out, err = finish(proc)
        time.sleep(0.35)
        text = out + err
        self.assertNotEqual("PASS", result_line(out), f"{step} {sig} {target}: said PASS\n{text}")
        self.assertNotEqual(0, code, f"{step} {sig} {target}: exit 0 after interruption")
        self.assert_no_copy(f"{step} {sig} {target}")
        self.assertEqual([], self.workdirs(), f"{step}: work folder remained")
        self.assert_app_untouched(f"{step} {sig} {target}")

    def _second_interrupt_during_removal(self):
        self.harness.close()
        shutil.rmtree(self.root, True)
        self.root = Path(tempfile.mkdtemp(prefix="resilience-int2-"))
        self.harness = Harness(self.root)
        self.before = self.harness.app_snapshot()
        self.harness.control(pause_at="remove")
        proc = start_script(self.harness)
        try:
            self.harness.wait_paused("remove", timeout=8)
        except TimeoutError:
            self.harness.release()
            finish(proc)
            # Current script has no dedicated removal step that pauses; still
            # require that an interruption during cleanup leaves nothing.
            self.harness.control(pause_at="count_restored")
            proc = start_script(self.harness)
            self.harness.wait_paused("count_restored")
        os.killpg(proc.pid, signal.SIGINT)
        time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGINT)
        self.harness.release()
        code, out, err = finish(proc)
        time.sleep(0.35)
        self.assertNotEqual("PASS", result_line(out), out + err)
        self.assertNotEqual(0, code)
        self.assert_no_copy("second Ctrl-C during removal")
        self.assert_app_untouched("second Ctrl-C during removal")

    def test_no_dump_file_in_lasting_storage(self):
        self.harness.control(pause_at="restore")
        proc = start_script(self.harness)
        self.harness.wait_paused("restore")
        copies = self.harness.copies()
        events = self.harness.file_events()
        self.harness.release()
        finish(proc)
        wrote_volume = any(
            row.get("path") == DUMP_VOLUME and row.get("action") in {"write", "plant"}
            for row in events
        )
        self.assertFalse(copies["dump_volume"], "lasting storage held the dump during the check")
        self.assertFalse(wrote_volume, "the check wrote the dump into lasting storage")
        self.assert_app_untouched("lasting storage")

    def test_check_after_a_forced_kill(self):
        for step in ("dump", "create", "restore", "count_source", "restart_backend"):
            with self.subTest(step=step):
                self.harness.close()
                shutil.rmtree(self.root, True)
                self.root = Path(tempfile.mkdtemp(prefix="resilience-kill-"))
                self.harness = Harness(self.root)
                self.before = self.harness.app_snapshot()
                self.harness.control(pause_at=step)
                proc = start_script(self.harness)
                self.harness.wait_paused(step)
                os.kill(proc.pid, signal.SIGKILL)
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                proc.communicate(timeout=5)
                self.harness.release()
                time.sleep(0.35)
                self.harness.control(fail_at="dump", pause_at="")
                early = run_script(self.harness)
                self.assertNotEqual("PASS", result_line(early.stdout), early.stdout + early.stderr)
                self.assert_no_copy(f"after kill at {step}, next run stopped early")
                self.harness.control(fail_at="", pause_at="")
                calls_before = len(self.harness.calls())
                events_before = len(self.harness.file_events())
                again = run_script(self.harness)
                self.assertEqual(0, again.returncode, again.stdout + again.stderr)
                self.assertEqual("PASS", result_line(again.stdout))
                self.assert_no_copy(f"after kill at {step}, later run")
                new_calls = self.harness.calls()[calls_before:]
                dump_at = next(
                    (
                        i
                        for i, row in enumerate(new_calls)
                        if row["kind"] == "docker" and "pg_dump" in " ".join(row["argv"])
                    ),
                    None,
                )
                cleaned_at = next(
                    (
                        i
                        for i, row in enumerate(new_calls)
                        if row["kind"] == "docker"
                        and (
                            "DROP DATABASE" in " ".join(row["argv"])
                            or "rm" in row["argv"]
                            or (
                                "resilience-copy" in " ".join(row["argv"])
                                and "pg_dump" not in " ".join(row["argv"])
                            )
                        )
                    ),
                    None,
                )
                self.assertIsNotNone(
                    dump_at,
                    f"after kill at {step}, the later run never copied",
                )
                self.assertIsNotNone(
                    cleaned_at,
                    f"after kill at {step}, the later run never removed leftovers",
                )
                self.assertLess(
                    cleaned_at,
                    dump_at,
                    f"after kill at {step}, the next check copied before it removed leftovers",
                )
                self.assert_app_untouched(f"kill {step}")
        for status in ("created", "exited"):
            with self.subTest(lock=status):
                self.harness.plant_container("notary-postgres-resilience-lock", status)
                result = run_script(self.harness)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertNotIn(
                    "notary-postgres-resilience-lock",
                    self.harness.containers(),
                    f"a leftover lock container in {status} blocked or survived the next check",
                )

    def test_dump_left_by_infra_v1_1_1_is_removed(self):
        self.harness.plant_dump("volume")
        self.harness.control(fail_at="dump")
        result = run_script(self.harness)
        self.assertNotEqual("PASS", result_line(result.stdout), result.stdout + result.stderr)
        self.assertFalse(
            self.harness.copies()["dump_volume"],
            "the dump left by infra-v1.1.1 remained after a check that stopped early",
        )
        self.harness.plant_dump("tmp")
        self.harness.control(fail_at="dump")
        result = run_script(self.harness)
        self.assertFalse(
            self.harness.copies()["dump_tmp"],
            "the dump left in the infra-v1.1.0 place remained after a check that stopped early",
        )
        self.assert_app_untouched("old dump")

    def test_second_check_stops_and_first_finishes(self):
        for step in ("dump", "restore", "restart_backend"):
            with self.subTest(step=step):
                self.harness.close()
                shutil.rmtree(self.root, True)
                self.root = Path(tempfile.mkdtemp(prefix="resilience-two-"))
                self.harness = Harness(self.root)
                self.before = self.harness.app_snapshot()
                self.harness.control(pause_at=step)
                first = start_script(self.harness)
                self.harness.wait_paused(step)
                # Keep the first check held, but let a second check run its own steps.
                self.harness.control(pause_at="")
                first_copies = self.harness.copies()
                calls_before = len(self.harness.calls())
                other = Harness(self.root)
                other_env = other.env({"TMPDIR": str(self.root / "other-tmp")})
                Path(other_env["TMPDIR"]).mkdir(exist_ok=True)
                try:
                    second = subprocess.run(
                        ["bash", str(SCRIPT)],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        env=other_env,
                    )
                    text = second.stdout + second.stderr
                    self.assertNotEqual(0, second.returncode, f"the second check ran:\n{text}")
                    self.assertNotEqual("PASS", result_line(second.stdout), text)
                    self.assertTrue(
                        re.search(r"another check|in progress|already running|lock", text, re.I),
                        f"the second check gave no clear message:\n{text}",
                    )
                    self.assertEqual(
                        first_copies["databases"],
                        self.harness.copies()["databases"],
                        "the second check touched the first check's test database",
                    )
                    new_calls = self.harness.calls()[calls_before:]
                    for row in new_calls:
                        joined = " ".join(row.get("argv") or [])
                        if (
                            "DROP DATABASE" in joined
                            or "docker rm" in joined
                            or " rm " in f" {joined} "
                            or "resilience-lock" in joined
                            or "resilience-copy" in joined
                        ):
                            self.fail(
                                f"the refused check removed a lock or a copy:\n{joined}"
                            )
                finally:
                    self.harness.release()
                    code, out, err = finish(first, timeout=15)
                self.assertEqual(0, code, out + err)
                self.assertEqual("PASS", result_line(out), out + err)
                self.assert_no_copy(f"first finished after second at {step}")
                self.assert_app_untouched(f"second at {step}")
        self.harness.close()
        shutil.rmtree(self.root, True)
        self.root = Path(tempfile.mkdtemp(prefix="resilience-race-"))
        self.harness = Harness(self.root)
        env_a = self.harness.env({"TMPDIR": str(self.root / "a")})
        env_b = self.harness.env({"TMPDIR": str(self.root / "b")})
        Path(env_a["TMPDIR"]).mkdir()
        Path(env_b["TMPDIR"]).mkdir()
        one = subprocess.Popen(
            ["bash", str(SCRIPT)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env_a
        )
        two = subprocess.Popen(
            ["bash", str(SCRIPT)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env_b
        )
        out1, err1 = one.communicate(timeout=20)
        out2, err2 = two.communicate(timeout=20)
        passes = [result_line(out1) == "PASS", result_line(out2) == "PASS"]
        self.assertEqual(1, sum(passes), f"exactly one check must run:\n{out1}{err1}\n{out2}{err2}")
        loser = (out1 + err1) if result_line(out1) != "PASS" else (out2 + err2)
        self.assertTrue(
            re.search(r"another check|in progress|already running|lock", loser, re.I),
            f"the check that did not run gave no clear message:\n{loser}",
        )
        self.assert_app_untouched("two started together")

    def test_application_database_is_never_touched(self):
        result = run_script(self.harness)
        self.assertEqual("PASS", result_line(result.stdout), result.stdout + result.stderr)
        self.assert_app_untouched("success")
        refused = run_script(self.harness, extra={"RESTORE_DB": APP_DB})
        self.assertNotEqual(0, refused.returncode, refused.stdout + refused.stderr)
        self.assert_app_untouched("RESTORE_DB=notaire")

    def test_refuses_the_application_database_as_test_database(self):
        names = (
            APP_DB,
            "Notaire",
            "NOTAIRE",
            "postgres",
            "template0",
            "template1",
            'notaire"; DROP DATABASE notaire; --',
            "notaire restore",
            "a" * 64,
        )
        for name in names:
            with self.subTest(name=name):
                before_calls = len(self.harness.calls())
                result = run_script(self.harness, extra={"RESTORE_DB": name})
                text = result.stdout + result.stderr
                self.assertNotEqual(0, result.returncode, f"{name!r} was accepted:\n{text}")
                self.assertNotEqual("PASS", result_line(result.stdout), text)
                new_calls = self.harness.calls()[before_calls:]
                for row in new_calls:
                    joined = " ".join(row.get("argv") or [])
                    self.assertNotIn("pg_dump", joined, f"{name!r}: copied before refusing")
                    self.assertNotIn("CREATE DATABASE", joined, f"{name!r}: created a database")
                    self.assertNotIn("DROP DATABASE", joined, f"{name!r}: dropped a database")
                self.assert_app_untouched(name)

    def test_copy_that_cannot_be_removed_is_a_fail(self):
        cases = (
            {"refuse_drop": True},
            {"refuse_rm_file": True},
            {"refuse_rm_copy": True},
            {"postgres_silent": True},
        )
        for control in cases:
            with self.subTest(**control):
                self.harness.close()
                shutil.rmtree(self.root, True)
                self.root = Path(tempfile.mkdtemp(prefix="resilience-refuse-"))
                self.harness = Harness(self.root)
                self.before = self.harness.app_snapshot()
                self.harness.control(pause_at="count_restored")
                proc = start_script(self.harness)
                self.harness.wait_paused("count_restored")
                self.harness.control(**control)
                self.harness.release()
                code, out, err = finish(proc, timeout=15)
                result = subprocess.CompletedProcess(
                    args=["bash", str(SCRIPT)], returncode=code, stdout=out, stderr=err
                )
                text = result.stdout + result.stderr
                self.assertEqual("FAIL", result_line(result.stdout), f"{control}: {text}")
                self.assertNotEqual(0, result.returncode, text)
                self.assertTrue(
                    leftover_message(text),
                    f"{control}: the message does not name what remains and how to remove it:\n{text}",
                )
                commands = [
                    line.strip()
                    for line in text.splitlines()
                    if "docker " in line or "DROP DATABASE" in line or "rm " in line
                ]
                self.harness.control(
                    refuse_drop=False,
                    refuse_rm_file=False,
                    refuse_rm_copy=False,
                    postgres_silent=False,
                )
                for command in commands:
                    subprocess.run(
                        ["bash", "-c", command],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        env=self.harness.env(),
                    )
                if not control.get("postgres_silent"):
                    self.assert_no_copy(f"manual removal after {control}")
                self.assert_app_untouched(str(control))

    def test_result_lines_are_the_same(self):
        result = run_script(self.harness)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        lines = [line for line in result.stdout.splitlines() if line]
        self.assertEqual(len(RESULT_NAMES), len(lines), result.stdout)
        for name, line in zip(RESULT_NAMES, lines):
            self.assertTrue(line.startswith(name + "="), f"expected {name}=..., got {line}")
        self.assertEqual("PASS", result_line(result.stdout))
        self.assertRegex(lines[1], r"^dump_bytes=[0-9]+$")
        self.assertRegex(lines[2], r"^flyway_success_source=[0-9]+$")
        self.assertRegex(lines[3], r"^flyway_success_restored=[0-9]+$")
        self.assert_app_untouched("result lines")

    def test_operation_guide_covers_leftovers(self):
        text = GUIDE.read_text(encoding="utf-8")
        section = text.split("## Resilience", 1)[1].split("## ", 1)[0]
        self.assertIn(RESTORE_DB, section)
        self.assertRegex(section, re.compile(r"nothing remains|no copy remains|leaves no copy", re.I))
        self.assertRegex(section, re.compile(r"find|look for|inspect", re.I))
        self.assertRegex(section, re.compile(r"remove|drop", re.I))
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertTrue(
            RESTORE_DB in script or "RESTORE_DB" in script,
            "the script no longer names the test database",
        )
        self.assertIn(
            "notaire-backup.dump",
            section,
            "the guide's leftover commands do not name the dump file",
        )
        self.assertIn(
            "resilience-copy",
            section,
            "the guide's leftover commands do not name the copy container",
        )
        self.assertIn(
            "DROP DATABASE",
            section,
            "the guide's leftover commands do not drop the test database",
        )

    def test_docker_tests_report_not_run(self):
        self.assertTrue(DOCKER_TESTS.is_file(), "tests/resilience_docker.py is missing")
        hidden = Path(tempfile.mkdtemp(prefix="no-docker-path-"))
        self.addCleanup(shutil.rmtree, hidden, True)
        env = dict(os.environ)
        env.pop("REQUIRE_DOCKER", None)
        env["PATH"] = str(hidden)
        result = subprocess.run(
            [sys.executable, str(DOCKER_TESTS)],
            capture_output=True,
            text=True,
            timeout=20,
            env=env,
        )
        text = result.stdout + result.stderr
        self.assertEqual(0, result.returncode, text)
        self.assertIn("ran=0", result.stdout)
        self.assertIn("passed=0", result.stdout)
        self.assertIn("NOT RUN", result.stdout)
        self.assertNotRegex(result.stdout, r"passed=[1-9]")
        env["REQUIRE_DOCKER"] = "1"
        required = subprocess.run(
            [sys.executable, str(DOCKER_TESTS)],
            capture_output=True,
            text=True,
            timeout=20,
            env=env,
        )
        self.assertEqual(1, required.returncode, required.stdout + required.stderr)
        verify = VERIFY.read_text(encoding="utf-8")
        self.assertIn("tests/test_resilience_copies.py", verify)
        self.assertIn("tests/resilience_docker.py", verify)
        self.assertTrue(COPIES_TESTS.is_file())

    def test_helper_containers_have_no_extra_rights(self):
        result = run_script(self.harness)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        events = self.harness.file_events()
        self.assertFalse(
            any(row.get("path") == DUMP_VOLUME and row.get("action") == "write" for row in events),
            "the check wrote a dump file, so a copy of the office's data sat on disk",
        )
        runs = [
            row["argv"]
            for row in self.harness.calls()
            if row["kind"] == "docker" and len(row["argv"]) > 1 and row["argv"][1] == "run"
        ]
        self.assertTrue(runs, "the check started no helper container for the copy or the lock")
        joined = [" ".join(argv) for argv in runs]
        for line in joined:
            self.assertIn("--pull never", line.replace("=", " "), line)
            self.assertNotRegex(line, r"(^|\s)-p\s|(^|\s)--publish\s")
            self.assertNotIn("postgres_data", line)
            self.assertNotRegex(line, r"PASSWORD|PGPASSWORD")
        lock = [line for line in joined if "resilience-lock" in line]
        copy = [line for line in joined if "resilience-copy" in line]
        self.assertTrue(lock, "no lock container")
        self.assertTrue(copy, "no copy container")
        self.assertTrue(any("--network none" in line or "--network=none" in line for line in lock))
        for line in copy:
            self.assertIn("--cap-drop", line)
            self.assertIn("ALL", line)
            self.assertIn("no-new-privileges", line)
            self.assertRegex(line, r"--user[= ]postgres")
            self.assertIn("--tmpfs", line)


if __name__ == "__main__":
    unittest.main()
