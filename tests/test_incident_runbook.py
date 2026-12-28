"""The incident runbook names commands that exist and does not claim a finished drill (#288).

#2612: production recovery keeps the office's data, uses the proxy port, and
never sends an operator to the development start script or a volume removal.
"""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

from _layout import INFRA

RUNBOOK = INFRA / "docs" / "INCIDENT-RUNBOOK.md"
OPERATION = INFRA / "docs" / "OPERATION.md"
ALERTS = INFRA / "docs" / "ALERT-RUNBOOKS.md"
PROD = "docker compose -f docker-compose.prod.yml --env-file .env"
HEALTH = (
    "curl -fsS --max-time 10 --retry 12 --retry-delay 5 --retry-connrefused "
    "http://localhost/actuator/health"
)
VOLUME = re.compile(r"(down\s+--volumes|down\s+-v\b|volume\s+rm\b|volume\s+prune\b|system\s+prune\b)")
KUBECTL = re.compile(r"\bkubectl apply\b")
KUSTOMIZE = re.compile(r"\bkustomize build\b[^\n]*overlays/")
WARNING = re.compile(r"pod restart loses the database", re.I)
UNPUBLISHED = re.compile(r"localhost:(8080|5432|3000)\b")
SKIP_PREFIXES = (".aisdlc/changes/", "docs/reports/")
SKIP_FILES = {"CHANGELOG.md"}
ALLOW_VOLUME = {
    "tests/resilience_docker.py",
    "tests/test_production_recovery.py",
}


WALK_SKIP_NAMES = {".git", "node_modules", "__pycache__", ".remember"}


def listed_files(pattern: str | None = None) -> list[str]:
    """Tracked files when this folder is its own git checkout; otherwise walk it.

    A factory line may hold infra/ as a plain folder, so git walks up to the
    adopter and ls-files lists nothing inside the nested tree.
    """
    toplevel = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=INFRA,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if Path(toplevel).resolve() == INFRA.resolve():
        command = ["git", "ls-files", "-z"]
        if pattern:
            command.append(pattern)
        out = subprocess.run(
            command,
            cwd=INFRA,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8")
        names = [path for path in out.split("\0") if path]
    else:
        names = []
        for path in INFRA.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(INFRA)
            if any(part in WALK_SKIP_NAMES for part in relative.parts):
                continue
            posix = relative.as_posix()
            if posix == ".aisdlc/changes" or posix.startswith(".aisdlc/changes/"):
                continue
            if pattern and not Path(posix).match(pattern):
                continue
            names.append(posix)
        names.sort()
    if not names:
        raise AssertionError("listed no files under the infrastructure folder")
    return names


def tracked(pattern: str) -> list[str]:
    pages = []
    for line in listed_files(pattern):
        if line in SKIP_FILES:
            continue
        if any(line.startswith(prefix) for prefix in SKIP_PREFIXES):
            continue
        pages.append(line)
    return pages


def deploy_command_at(text: str) -> int | None:
    found = [match.start() for match in KUBECTL.finditer(text)]
    found += [match.start() for match in KUSTOMIZE.finditer(text)]
    return min(found) if found else None


def warning_before_command(text: str) -> bool:
    at = deploy_command_at(text)
    if at is None:
        return True
    before = text[:at].lower()
    return bool(WARNING.search(before)) and "office" in before and "loses the database" in before


def section(text: str, heading: str) -> str:
    marker = f"## {heading}"
    if marker not in text:
        marker = f"### {heading}"
    if marker not in text:
        return ""
    rest = text.split(marker, 1)[1]
    nxt = re.search(r"\n## ", rest)
    return rest[: nxt.start()] if nxt else rest


def scenario(text: str, heading: str) -> str:
    marker = f"### {heading}"
    if marker not in text:
        return ""
    rest = text.split(marker, 1)[1]
    nxt = re.search(r"\n### |\n## ", rest)
    return rest[: nxt.start()] if nxt else rest


def commands_in(body: str) -> list[str]:
    found = re.findall(r"`([^`]+)`", body)
    return [item for item in found if item.startswith(("curl ", "docker ", "bash "))]


class IncidentRunbookTest(unittest.TestCase):
    def test_runbook_uses_real_commands_and_does_not_claim_a_drill(self) -> None:
        self.assertTrue(RUNBOOK.is_file(), "infra/docs/INCIDENT-RUNBOOK.md is missing")
        text = RUNBOOK.read_text(encoding="utf-8")
        for required in (
            "curl -fsS http://localhost/actuator/health",
            "bash infra/scripts/verify-signals.sh --with-grafana-panels",
            "docker logs notary-backend",
            "docker logs notary-postgres",
            "## Scenarios",
            "## Escalation",
            "## Communication",
            "## Post-incident",
            "## Recovery checklist",
            PROD,
        ):
            self.assertIn(required, text, required)
        self.assertIn("no on-call rota is configured", text.lower())
        self.assertNotIn("drill completed", text.lower())
        self.assertNotIn("team trained", text.lower())
        self.assertIn("INCIDENT-RUNBOOK.md", OPERATION.read_text(encoding="utf-8"))
        self.assertTrue((INFRA / "scripts" / "check-infra.sh").is_file())
        self.assertTrue((INFRA / "scripts" / "verify-signals.sh").is_file())

    def test_runbook_runs_the_development_script_on_production(self) -> None:
        """Bug: the incident runbook recovered production with start.sh (#2612)."""
        text = RUNBOOK.read_text(encoding="utf-8")
        production = text
        self.assertNotIn("localhost:8080", production)
        for line in production.splitlines():
            if "workspace/stack/start.sh" in line:
                self.assertIn("never on an office", line.lower(), line)
        self.assertIn("curl -fsS http://localhost/actuator/health", text)
        self.assertIn("folder of the installation", text.lower())

    def test_alerts_do_not_use_unpublished_ports_start_script_or_volumes(self) -> None:
        """Bug: TargetDown used start.sh, BackendDown used 8080, HostDiskLow removed volumes (#2612)."""
        text = ALERTS.read_text(encoding="utf-8")
        for heading in ("BackendDown", "TargetDown", "HostDiskLow"):
            body = section(text, heading)
            self.assertTrue(body, heading)
            self.assertIsNone(UNPUBLISHED.search(body), heading)
            self.assertNotIn("workspace/stack/start.sh", body, heading)
            self.assertIsNone(VOLUME.search(body), heading)
            self.assertNotIn("docker system prune", body)
            self.assertNotIn("docker container prune", body)
            self.assertNotRegex(body.lower(), r"remove unused images and volumes")

    def test_runbook_waits_are_in_the_recovery_steps(self) -> None:
        """The operator does not guess: every up waits, and the last step is HEALTH."""
        text = RUNBOOK.read_text(encoding="utf-8")
        for heading in (
            "Application health is not OK",
            "Postgres is not accepting connections",
        ):
            body = scenario(text, heading)
            self.assertTrue(body, heading)
            commands = commands_in(body)
            self.assertTrue(commands, heading)
            ups = [command for command in commands if "up -d" in command]
            self.assertTrue(ups, f"{heading} has no up -d")
            for command in ups:
                self.assertIn("--wait", command, command)
                self.assertIn("--wait-timeout", command, command)
            for index, command in enumerate(commands):
                if re.search(r"\brestart\b", command):
                    self.assertLess(index + 1, len(commands), command)
                    nxt = commands[index + 1]
                    self.assertIn("up -d", nxt, nxt)
                    self.assertIn("--wait", nxt, nxt)
                    self.assertIn("--wait-timeout", nxt, nxt)
            self.assertEqual(HEALTH, commands[-1], heading)

    def test_checklist_needs_no_unpublished_port_start_script_or_volume_removal(self) -> None:
        text = RUNBOOK.read_text(encoding="utf-8")
        body = section(text, "Recovery checklist")
        self.assertIn("http://localhost/actuator/health", body)
        self.assertIsNone(UNPUBLISHED.search(body), body)
        self.assertNotIn("workspace/stack/start.sh", body)
        self.assertIsNone(VOLUME.search(body), body)
        self.assertNotIn("check-infra.sh", body)

    def test_no_operating_page_deletes_a_volume(self) -> None:
        offenders = []
        for relative in tracked("*.md"):
            text = (INFRA / relative).read_text(encoding="utf-8")
            if VOLUME.search(text):
                offenders.append(relative)
        self.assertEqual([], offenders)

    def test_kubernetes_pages_warn_before_the_deploy_command(self) -> None:
        found = []
        offenders = []
        for relative in tracked("*.md"):
            text = (INFRA / relative).read_text(encoding="utf-8")
            if deploy_command_at(text) is None:
                continue
            found.append(relative)
            if not warning_before_command(text):
                offenders.append(relative)
        self.assertTrue(found, "no Kubernetes deploy page was found")
        self.assertEqual([], offenders)
        for expected in (
            "deploy/kustomize/README.md",
            "docs/OPERATION.md",
            "docs/ENVIRONMENTS.md",
        ):
            self.assertIn(expected, found)

    def test_scripts_that_remove_volumes_name_their_own_project(self) -> None:
        offenders = []
        for relative in listed_files():
            path = INFRA / relative
            if path.suffix not in {".sh", ".py"}:
                continue
            if relative.startswith("tests/") and relative not in ALLOW_VOLUME:
                continue
            text = path.read_text(encoding="utf-8")
            if not VOLUME.search(text) and "volume rm" not in text:
                continue
            if relative in ALLOW_VOLUME:
                if "self.volume" not in text and "self.project" not in text and "-p" not in text:
                    offenders.append(relative)
                continue
            offenders.append(relative)
        self.assertEqual([], offenders)


if __name__ == "__main__":
    unittest.main()
