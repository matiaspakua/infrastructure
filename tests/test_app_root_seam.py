#!/usr/bin/env python3
"""Contract tests for the declared infrastructure adopter seam."""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]


class AppRootSeamTest(unittest.TestCase):
    def resolve_python(self, checkout: Path, env: dict[str, str]) -> str:
        proc = subprocess.run(
            ["python3", "-c", "from _layout import APP_ROOT; print(APP_ROOT or '')"],
            cwd=checkout / "tests", env=env, text=True, capture_output=True, check=True,
        )
        return proc.stdout.strip()

    def resolve_shell(self, checkout: Path, env: dict[str, str]) -> str:
        proc = subprocess.run(
            ["bash", "-c", '. scripts/common.sh; printf "%s" "${NOTAIRE_APP_ROOT:-}"'],
            cwd=checkout, env=env, text=True, capture_output=True, check=True,
        )
        return proc.stdout.strip()

    def test_app_root_resolution_matrix(self):
        """All 2×2×2 cases use only the variable or ops/system.yaml."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for has_variable, has_descriptor, has_compose in itertools.product((False, True), repeat=3):
                with self.subTest(variable=has_variable, descriptor=has_descriptor, compose=has_compose):
                    parent = root / f"{has_variable}-{has_descriptor}-{has_compose}"
                    checkout = parent / "infra"
                    shutil.copytree(INFRA, checkout, ignore=shutil.ignore_patterns(".git", "__pycache__"))
                    if has_descriptor:
                        (parent / "ops").mkdir()
                        (parent / "ops" / "system.yaml").write_text("system: {}\n", encoding="utf-8")
                    if has_compose:
                        (parent / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
                    explicit = root / "explicit-app" if has_variable else None
                    if explicit:
                        explicit.mkdir(exist_ok=True)
                    env = os.environ.copy()
                    env.pop("NOTAIRE_APP_ROOT", None)
                    if explicit:
                        env["NOTAIRE_APP_ROOT"] = str(explicit)
                    expected = str(explicit or (parent if has_descriptor else ""))
                    self.assertEqual(expected, self.resolve_python(checkout, env))
                    self.assertEqual(expected, self.resolve_shell(checkout, env))
