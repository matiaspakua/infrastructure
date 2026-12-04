#!/usr/bin/env python3
"""Repository topology and CI contracts for the four-repository split."""

from __future__ import annotations

import re
import unittest
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]


class SplitTopologyTest(unittest.TestCase):
    def test_markdown_has_no_monorepo_paths(self):
        offenders = []
        forbidden = re.compile(r"(?:bash|python3)\s+(?:infra/|workspace/)")
        for path in INFRA.rglob("*.md"):
            if ".git" not in path.parts and forbidden.search(path.read_text(encoding="utf-8")):
                offenders.append(str(path.relative_to(INFRA)))
        self.assertEqual([], offenders, f"monorepo commands in Markdown: {offenders}")

    def test_docs_name_four_repositories(self):
        readme = (INFRA / "README.md").read_text(encoding="utf-8").lower()
        for repository in ("notaire", "infrastructure", "notaire-security", "notaire-testing"):
            self.assertIn(repository, readme)

    def test_readme_pin_matches_agents(self):
        readme = (INFRA / "README.md").read_text(encoding="utf-8")
        agents = (INFRA / "AGENTS.md").read_text(encoding="utf-8")
        pin = re.search(r"infra-v\d+\.\d+\.\d+", readme)
        self.assertIsNotNone(pin)
        self.assertIn(pin.group(0), agents)

    def test_ci_workflow_remains_owner_managed(self):
        ci = (INFRA / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("run: bash verify.sh", ci)
        self.assertIn("npx --yes @kubernetes/kustomize build deploy/kustomize/base >/dev/null || true", ci)
        self.assertNotIn("markdownlint-cli2", ci)
        self.assertNotIn("as-submodule:", ci)
