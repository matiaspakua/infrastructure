#!/usr/bin/env python3
"""Integration contracts for standalone and submodule verification."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]


class VerifyModesTest(unittest.TestCase):
    def clone(self, destination: Path) -> None:
        subprocess.run(["git", "clone", "-q", str(INFRA), str(destination)], check=True)
        shutil.copytree(
            INFRA / "tests",
            destination / "tests",
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        workflow = destination / ".github" / "workflows" / "ci.yml"
        workflow.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(INFRA / ".github" / "workflows" / "ci.yml", workflow)

    def run_verify(self, checkout: Path) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.pop("NOTAIRE_APP_ROOT", None)
        env["INFRA_VERIFY_CHILD"] = "1"
        return subprocess.run(["bash", "verify.sh"], cwd=checkout, env=env, text=True, capture_output=True)

    def test_verify_standalone_in_clean_clone(self):
        if os.environ.get("INFRA_VERIFY_CHILD") == "1":
            self.assertTrue((INFRA / "verify.sh").is_file())
            return
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "standalone"
            self.clone(checkout)
            result = self.run_verify(checkout)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("OK (skipped=", result.stdout + result.stderr)

    def test_verify_as_submodule_under_adopter(self):
        if os.environ.get("INFRA_VERIFY_CHILD") == "1":
            self.assertTrue((INFRA / "verify.sh").is_file())
            return
        with tempfile.TemporaryDirectory() as tmp:
            adopter = Path(tmp) / "notaire"
            (adopter / "ops").mkdir(parents=True)
            (adopter / "ops" / "system.yaml").write_text("system: {}\n", encoding="utf-8")
            checkout = adopter / "infra"
            self.clone(checkout)
            result = self.run_verify(checkout)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("OK", result.stdout + result.stderr)

    def test_verify_runs_every_test_file(self):
        verify = (INFRA / "verify.sh").read_text(encoding="utf-8")
        self.assertIn("python3 -m unittest discover -s tests -t tests -p 'test_*.py'", verify)
