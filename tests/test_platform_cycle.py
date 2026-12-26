#!/usr/bin/env python3
"""Guards the platform cycle: environments, prod overlay, SLOs, k6 profiles, manifest validation."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

from _layout import INFRA

DOCS = INFRA / "docs"
ALERTS = (
    INFRA / "observability" / "prometheus" / "alert-rules.yml",
    INFRA / "observability" / "prometheus" / "alert-rules-stack.yml",
)
K6 = INFRA / "performance" / "k6" / "load-test.js"
PROD = INFRA / "deploy" / "kustomize" / "overlays" / "prod" / "kustomization.yaml"
CLOUD = INFRA / "observability" / "docker-compose.cloud.yml"


def alert_names() -> list[str]:
    names: list[str] = []
    for path in ALERTS:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for group in document["groups"]:
            for rule in group["rules"]:
                if "alert" in rule:
                    names.append(rule["alert"])
    return names


class EnvironmentDocsTest(unittest.TestCase):
    def test_environment_guide_covers_every_runtime(self) -> None:
        text = (DOCS / "ENVIRONMENTS.md").read_text(encoding="utf-8")
        for snippet in (
            "docker-compose.yml",
            "docker-compose.cloud.yml",
            "docker-compose.prod.yml",
            "overlays/staging",
            "overlays/prod",
            "notaire_notary-network",
            "INFRA_CLOUD=1",
            "127.0.0.1:4318",
            "ACTUATOR_USER",
            "ACTUATOR_PASSWORD",
        ):
            self.assertIn(snippet, text, snippet)

    def test_secret_matrix_names_the_credentials(self) -> None:
        text = (DOCS / "CONFIG-SECRET-MATRIX.md").read_text(encoding="utf-8")
        for key in (
            "POSTGRES_PASSWORD",
            "JWT_SECRET",
            "NOTAIRE_MFA_ENCRYPTION_KEY",
            "ACTUATOR_PASSWORD",
            "APP_ADMIN_PASSWORD",
            "POSTGRES_EXPORTER_PASSWORD",
            "GRAFANA_ADMIN_PASSWORD",
            "SONAR_DB_PASSWORD",
        ):
            self.assertIn(key, text, key)
        self.assertIn("notaire-secrets", text)

    def test_configuration_guide_does_not_claim_a_literal_actuator_password(self) -> None:
        text = (DOCS / "CONFIGURATION.md").read_text(encoding="utf-8")
        self.assertNotIn("literal `admin`/`admin`", text)
        self.assertIn("username_file", text)
        self.assertIn("ACTUATOR_PASSWORD", text)


class ProdOverlayTest(unittest.TestCase):
    def test_prod_overlay_pins_the_product_images(self) -> None:
        text = PROD.read_text(encoding="utf-8")
        self.assertIn("environment: production", text)
        self.assertIn("ghcr.io/matiaspakua/notaire/backend", text)
        self.assertIn("ghcr.io/matiaspakua/notaire/frontend", text)
        self.assertIn("newTag: 0.12.0", text)


class CloudComposeTest(unittest.TestCase):
    def test_cloud_override_reaches_the_host(self) -> None:
        text = CLOUD.read_text(encoding="utf-8")
        for snippet in (
            "127.0.0.1:4318:4318",
            "notary-backend:host-gateway",
            "notaire-frontend:host-gateway",
            "notary-postgres:host-gateway",
            "notary-pgadmin:host-gateway",
        ):
            self.assertIn(snippet, text, snippet)


class SloRunbookTest(unittest.TestCase):
    def test_every_alert_has_a_runbook_and_an_sli(self) -> None:
        runbook = (DOCS / "ALERT-RUNBOOKS.md").read_text(encoding="utf-8")
        slo = (DOCS / "SLO.md").read_text(encoding="utf-8")
        names = alert_names()
        self.assertGreaterEqual(len(names), 12, names)
        for name in names:
            self.assertIn(f"## {name}", runbook, name)
            self.assertIn(name, slo, name)
        self.assertIn("p95", slo)
        self.assertIn("CU74", slo)
        self.assertIn("rate<0.01", slo)


class K6ProfileTest(unittest.TestCase):
    def test_smoke_and_load_profiles_share_cu74_thresholds(self) -> None:
        text = K6.read_text(encoding="utf-8")
        self.assertIn("K6_PROFILE", text)
        self.assertIn("smoke:", text)
        self.assertIn("load:", text)
        self.assertIn("target: 1", text)
        self.assertIn("target: 10", text)


class PlatformScriptsTest(unittest.TestCase):
    def test_scripts_parse(self) -> None:
        for name in ("validate-manifests.sh", "resilience-check.sh"):
            path = INFRA / "scripts" / name
            self.assertTrue(path.is_file(), name)
            result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_resilience_script_restores_without_dropping_the_app_database(self) -> None:
        text = (INFRA / "scripts" / "resilience-check.sh").read_text(encoding="utf-8")
        self.assertIn("pg_dump", text)
        self.assertIn("pg_restore", text)
        self.assertIn("flyway_schema_history", text)
        self.assertIn("docker restart", text)
        self.assertNotIn("DROP DATABASE IF EXISTS notaire;", text)
        self.assertNotIn("DROP DATABASE IF EXISTS ${PGDB}", text)

    @unittest.skipUnless(shutil.which("kustomize") and shutil.which("kubeconform"), "kustomize and kubeconform required")
    def test_manifests_pass_kubeconform(self) -> None:
        result = subprocess.run(
            ["bash", str(INFRA / "scripts" / "validate-manifests.sh")],
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS staging", result.stdout)
        self.assertIn("PASS prod", result.stdout)
        self.assertGreaterEqual(result.stdout.count("Valid: 11"), 2, result.stdout)


def load_tests(loader, tests, pattern):
    """verify.sh lists this file; also run the closed-in TMPDIR guards (#2611)."""
    suite = unittest.TestSuite()
    suite.addTests(tests)
    suite.addTests(loader.loadTestsFromName("test_gate_tmpdir"))
    suite.addTests(loader.loadTestsFromName("test_prometheus_actuator_credentials"))
    return suite


if __name__ == "__main__":
    unittest.main()
