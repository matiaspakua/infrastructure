#!/usr/bin/env python3
"""Contract for the always-loaded infrastructure agent instructions."""

from __future__ import annotations

import os
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]


class AgentsContractTest(unittest.TestCase):
    def test_agents_md_contract(self):
        agents = (INFRA / "AGENTS.md").read_text(encoding="utf-8")
        for required in ("CONSTITUTION.md", "AGENTS.md", "bash verify.sh", "NOTAIRE_APP_ROOT", "SYSTEM_DESCRIPTOR"):
            self.assertIn(required, agents)

    @unittest.skipUnless(
        os.environ.get("NOTAIRE_APP_ROOT")
        and (Path(os.environ["NOTAIRE_APP_ROOT"]) / "AGENTS.md").is_file(),
        "requires adopter AGENTS.md",
    )
    def test_agents_pin_matches_adopter(self):
        adopter_agents = Path(os.environ["NOTAIRE_APP_ROOT"]) / "AGENTS.md"
        self.assertTrue(adopter_agents.is_file())
        self.assertIn("infra-v1.0.1", adopter_agents.read_text(encoding="utf-8"))
