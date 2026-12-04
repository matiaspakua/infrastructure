"""Guards for the multi-system descriptor contract (#2512 / matiaspakua/notaire#2512)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDER = ROOT / "scripts" / "render-system.py"
FIXTURE = ROOT / "systems" / "fixtures" / "example.yaml"
SCHEMA = ROOT / "systems" / "schema.json"
COMMON = ROOT / "scripts" / "common.sh"


class SystemDescriptorTest(unittest.TestCase):
    def test_system_descriptor_follows_app_root(self) -> None:
        common = COMMON.read_text(encoding="utf-8")
        self.assertIn('"$NOTAIRE_APP_ROOT/ops/system.yaml"', common)
        self.assertIn('"$INFRA_DIR/systems/fixtures/example.yaml"', common)

    def test_schema_and_fixture_exist(self) -> None:
        self.assertTrue(SCHEMA.is_file())
        self.assertTrue(FIXTURE.is_file())
        self.assertTrue((ROOT / "docs" / "SYSTEM-CONTRACT.md").is_file())

    def test_render_fixture_writes_env_and_summary(self) -> None:
        env = os.environ.copy()
        env["SYSTEM_DESCRIPTOR"] = str(FIXTURE)
        proc = subprocess.run(
            [sys.executable, str(RENDER)],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        env_file = ROOT / "observability" / "generated" / "system.env"
        summary = ROOT / "observability" / "generated" / "system-summary.json"
        self.assertTrue(env_file.is_file())
        self.assertTrue(summary.is_file())
        text = env_file.read_text(encoding="utf-8")
        self.assertIn("APP_NETWORK=notaire_notary-network", text)
        self.assertIn("SYSTEM_ID=notaire", text)
        data = json.loads(summary.read_text(encoding="utf-8"))
        self.assertEqual(data["system"]["id"], "notaire")
        self.assertGreaterEqual(len(data["scrape"]), 1)

    def test_render_rejects_incomplete_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.yaml"
            bad.write_text("system:\n  id: x\n", encoding="utf-8")
            env = os.environ.copy()
            env["SYSTEM_DESCRIPTOR"] = str(bad)
            proc = subprocess.run(
                [sys.executable, str(RENDER)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("invalid", (proc.stderr + proc.stdout).lower())


if __name__ == "__main__":
    unittest.main()
