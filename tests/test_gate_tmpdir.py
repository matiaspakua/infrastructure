#!/usr/bin/env python3
"""Gate helpers honour TMPDIR closed in (#2611, NOTA-1).

Each bug test is named after the defect it pins. Temp files are observed through
a mktemp wrapper so the tests never list or write the system temp folder.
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

from _layout import INFRA

SCRIPTS = INFRA / "scripts"
VERIFY = INFRA / "verify.sh"
ACTUATOR = SCRIPTS / "ensure-actuator-credentials.sh"
MFA = SCRIPTS / "ensure-mfa-encryption-key.sh"
MANIFESTS = SCRIPTS / "validate-manifests.sh"
RESILIENCE = SCRIPTS / "resilience-check.sh"

MKTEMP_CALL = re.compile(r"\bmktemp\b")
TMPDIR_TEMPLATE = re.compile(r"\$\{TMPDIR:-/tmp\}|\$TMPDIR|\$\{TMPDIR\}")
HARDCODED_TMP = re.compile(r"/tmp/")


def _script_files() -> list[Path]:
    files = sorted(SCRIPTS.glob("*.sh"))
    files.append(VERIFY)
    return files


def _violations(path: Path) -> list[str]:
    found: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if HARDCODED_TMP.search(line):
            found.append(f"{path.name}:{number}: hard-coded /tmp path: {stripped}")
        if MKTEMP_CALL.search(line) and not TMPDIR_TEMPLATE.search(line):
            found.append(f"{path.name}:{number}: mktemp ignores TMPDIR: {stripped}")
        if "mktemp --suffix" in line:
            found.append(f"{path.name}:{number}: GNU-only mktemp --suffix: {stripped}")
    return found


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


class MktempWrap:
    """Record every mktemp call and create the file under a folder we control."""

    def __init__(self, work: Path, helper_tmpdir: str | None):
        self.work = work
        self.helper_tmpdir = helper_tmpdir
        self.log = work / "mktemp.log"
        self.bin = work / "bin"
        self.created = work / "created"
        self.bin.mkdir(exist_ok=True)
        self.created.mkdir(exist_ok=True)
        wrapper = self.bin / "mktemp"
        allowed = [str(self.created), str(self.work)]
        if helper_tmpdir:
            allowed.append(helper_tmpdir)
        wrapper.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys, tempfile\n"
            f"log = {str(self.log)!r}\n"
            f"fallback = {str(self.created)!r}\n"
            f"allowed = {allowed!r}\n"
            "os.makedirs(fallback, exist_ok=True)\n"
            "args = sys.argv[1:]\n"
            "template = ''\n"
            "for a in args:\n"
            "    if a.startswith('-'):\n"
            "        continue\n"
            "    template = a\n"
            "    break\n"
            "directory = '-d' in args\n"
            "parent = fallback\n"
            "prefix = 'tmp.'\n"
            "if template and ('XXXXXX' in template or '/' in template):\n"
            "    wanted = os.path.dirname(template) or fallback\n"
            "    prefix = os.path.basename(template).replace('X', '') or 'tmp.'\n"
            "    if any(os.path.abspath(wanted).startswith(os.path.abspath(root)) for root in allowed):\n"
            "        parent = wanted\n"
            "        os.makedirs(parent, exist_ok=True)\n"
            "if directory:\n"
            "    path = tempfile.mkdtemp(prefix=prefix, dir=parent)\n"
            "else:\n"
            "    fd, path = tempfile.mkstemp(prefix=prefix, dir=parent)\n"
            "    os.close(fd)\n"
            "with open(log, 'a', encoding='utf-8') as fh:\n"
            "    fh.write(repr(args) + '\\t' + path + '\\t' + (template or 'BARE') + '\\n')\n"
            "print(path)\n",
            encoding="utf-8",
        )
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)

    def env(self, *, unset_tmpdir: bool = False) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        if unset_tmpdir:
            env.pop("TMPDIR", None)
        elif self.helper_tmpdir is not None:
            env["TMPDIR"] = self.helper_tmpdir
        return env

    def records(self) -> list[tuple[str, str, str]]:
        if not self.log.is_file():
            return []
        rows = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            args, path, template = line.split("\t")
            rows.append((args, path, template))
        return rows


def _run_helper(script: Path, args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )


class GateTmpdirTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="gate-tmpdir-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def _fresh_tmpdir(self) -> Path:
        path = self.work / "helper-tmp"
        path.mkdir()
        return path

    def test_actuator_helper_mktemp_ignores_tmpdir(self):
        tmpdir = self._fresh_tmpdir()
        wrap = MktempWrap(self.work, str(tmpdir))
        env_file = self.work / "actuator.env"
        env_file.write_text("ACTUATOR_PASSWORD=change-me\n", encoding="utf-8")
        result = _run_helper(ACTUATOR, [str(env_file)], wrap.env())
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        records = wrap.records()
        self.assertTrue(records, "ensure-actuator-credentials.sh made no temp file")
        for _args, path, template in records:
            self.assertNotEqual("BARE", template, "bare mktemp ignores TMPDIR")
            self.assertTrue(_under(Path(path), tmpdir), f"temp file {path} is outside TMPDIR {tmpdir}")
        source = ACTUATOR.read_text(encoding="utf-8")
        self.assertRegex(source, r'mktemp\s+"\$\{TMPDIR:-/tmp\}/')

    def test_mfa_key_helper_mktemp_ignores_tmpdir(self):
        tmpdir = self._fresh_tmpdir()
        wrap = MktempWrap(self.work, str(tmpdir))
        env_file = self.work / "mfa.env"
        env_file.write_text("OTHER=1\n", encoding="utf-8")
        result = _run_helper(MFA, [str(env_file)], wrap.env())
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        records = wrap.records()
        self.assertTrue(records, "ensure-mfa-encryption-key.sh made no temp file")
        for _args, path, template in records:
            self.assertNotEqual("BARE", template, "bare mktemp ignores TMPDIR")
            self.assertTrue(_under(Path(path), tmpdir), path)
        source = MFA.read_text(encoding="utf-8")
        self.assertRegex(source, r'mktemp\s+"\$\{TMPDIR:-/tmp\}/')

    def test_validate_manifests_uses_gnu_only_mktemp_suffix(self):
        text = MANIFESTS.read_text(encoding="utf-8")
        self.assertFalse(
            "mktemp --suffix" in text,
            "validate-manifests.sh uses GNU-only mktemp --suffix, which BSD mktemp rejects",
        )
        self.assertRegex(text, r"mktemp\s+.*\$\{TMPDIR:-/tmp\}")

    def test_resilience_check_hard_codes_tmp_paths(self):
        text = RESILIENCE.read_text(encoding="utf-8")
        self.assertFalse("/tmp/notaire-backup.dump" in text, "resilience-check.sh hard-codes /tmp/notaire-backup.dump")
        self.assertFalse("/tmp/notaire-pg-restore.log" in text, "resilience-check.sh hard-codes /tmp/notaire-pg-restore.log")
        self.assertNotRegex(text, r"(^|[\s\"'=])/tmp/")
        self.assertRegex(text, r"mktemp\s+-d\s+\"\$\{TMPDIR:-/tmp\}/")

    def test_every_script_temp_file_honours_tmpdir(self):
        problems: list[str] = []
        files = _script_files()
        self.assertTrue(files, "no infrastructure scripts found")
        for path in files:
            problems.extend(_violations(path))
        self.assertEqual([], problems, "\n".join(problems))

    def test_helpers_work_with_tmpdir_unset(self):
        wrap = MktempWrap(self.work, helper_tmpdir=None)
        env_file = self.work / "unset.env"
        env_file.write_text("ACTUATOR_PASSWORD=change-me\n", encoding="utf-8")
        result = _run_helper(ACTUATOR, [str(env_file)], wrap.env(unset_tmpdir=True))
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        records = wrap.records()
        self.assertTrue(records, "helper made no temp file with TMPDIR unset")
        for _args, _path, template in records:
            self.assertNotEqual("BARE", template, "bare mktemp with TMPDIR unset")
            self.assertTrue(
                template.startswith("/tmp/") or "${TMPDIR:-/tmp}" in template,
                f"TMPDIR unset must fall back to the system temp folder, got {template}",
            )
        for script in (ACTUATOR, MFA, MANIFESTS, RESILIENCE):
            self.assertIn("${TMPDIR:-/tmp}", script.read_text(encoding="utf-8"), script.name)


if __name__ == "__main__":
    unittest.main()
