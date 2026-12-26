# Gate helpers honour TMPDIR closed in (NOTA-1)

Issue: #2611 (factory intent NOTA-1)

## Why

Intent NOTA-1 makes Notaire's pull-request gate pass on a clean `main` and give the same verdict
closed in (macOS, no network, writes only in the checkout and the given `TMPDIR`) as with network.
The full plan, with every scenario of the intent, is the notaire change record
`notaire/docs/openspec/changes/gate-passes-closed-in-boot-4-2-1.md`. This record covers only what
NOTA-1 changes in infrastructure, which is a git submodule of notaire at `infra/` and is delivered
first (multi-team contract order).

Measured closed in at base `4122adb40c1b`: `infra/tests/test_prometheus_actuator_credentials.py`
fails 3 tests because `scripts/ensure-actuator-credentials.sh:19` calls bare `mktemp`, which on
macOS (Darwin 27) ignores `TMPDIR` and is refused by containment. The same bare call is in
`scripts/ensure-mfa-encryption-key.sh:20`. `scripts/validate-manifests.sh:24` uses the GNU-only
`mktemp --suffix=.yaml`, which BSD `mktemp` rejects, and `scripts/resilience-check.sh:29,82-83`
writes fixed `/tmp/notaire-*` paths (two runs at once share them).

## What changes

- `scripts/ensure-actuator-credentials.sh` and `scripts/ensure-mfa-encryption-key.sh` make their
  temp file with `mktemp "${TMPDIR:-/tmp}/<name>.XXXXXX"`.
- `scripts/validate-manifests.sh` makes a portable temp file in `TMPDIR` (no `--suffix`).
- `scripts/resilience-check.sh` puts its dump and restore log in a `mktemp -d
  "${TMPDIR:-/tmp}/notaire-resilience.XXXXXX"` folder, removed on exit.
- A static self-test lists every `mktemp`/fixed `/tmp/` use in `scripts/*.sh` and `verify.sh` and
  fails on one that does not go through `TMPDIR`.
- Nothing else changes: no compose file, manifest, alert rule or credential value.

## Acceptance scenarios

1. WHEN `scripts/ensure-actuator-credentials.sh` runs with `TMPDIR` set to a fresh folder THEN its temp file is created under that folder and nothing new appears in the system's temp folder, AND `tests/test_prometheus_actuator_credentials.py` passes closed in.
2. WHEN `scripts/ensure-mfa-encryption-key.sh` runs with `TMPDIR` set THEN its temp file is created under `TMPDIR`.
3. WHEN `scripts/validate-manifests.sh` runs on macOS (BSD `mktemp`) or Linux THEN it makes its temp file without `--suffix` and gives the same verdict.
4. WHEN two `scripts/resilience-check.sh` runs share the machine, each with its own `TMPDIR` THEN they write no common path.
5. WHEN any script under `scripts/` or `verify.sh` makes a temp file that ignores `TMPDIR` THEN the static self-test fails and names the file and line.
6. WHEN these scripts run with no `TMPDIR` set, on macOS or Linux THEN they still work, in the system's own temp folder.

## Test plan

Each test is written first and fails at base `4122adb40c1b`, and is named after the bug it pins.

| Scenario | Test that proves it |
|---|---|
| Scenario 1 | `tests/test_gate_tmpdir.py::test_actuator_helper_mktemp_ignores_tmpdir` (run with a fresh `TMPDIR`, assert the file was made there); existing `tests/test_prometheus_actuator_credentials.py` |
| Scenario 2 | `tests/test_gate_tmpdir.py::test_mfa_key_helper_mktemp_ignores_tmpdir` |
| Scenario 3 | `tests/test_gate_tmpdir.py::test_validate_manifests_uses_gnu_only_mktemp_suffix` |
| Scenario 4 | `tests/test_gate_tmpdir.py::test_resilience_check_hard_codes_tmp_paths` (static: no fixed `/tmp/` path; dump and log under a `TMPDIR` folder) |
| Scenario 5 | `tests/test_gate_tmpdir.py::test_every_script_temp_file_honours_tmpdir` (static lint over every `scripts/*.sh` and `verify.sh`, all checked) |
| Scenario 6 | `tests/test_gate_tmpdir.py::test_helpers_work_with_tmpdir_unset` (env without `TMPDIR`) |

Invariant (rule 4): every temp file an infrastructure script makes lies under `TMPDIR`, or the
system's temp folder when unset — proved by the static lint over the finite script list
(Scenario 5) and the dynamic runs (Scenarios 1, 2, 6). `tests/test_gate_tmpdir.py` is added to
`verify.sh` if `verify.sh` does not already discover `tests/test_*.py`.

## Traceability

#2611 / NOTA-1 → scenarios 1–6 above (serve notaire scenarios 5, 6, 12 and 13) →
`tests/test_gate_tmpdir.py` → commit on branch `factory/NOTA-1` of infrastructure → its pull
request, merged first and with a merge commit (never squashed or rebased) → in this line the changed files are copied into
`notaire/infra/` (not recorded by git) → a person's follow-up commit on notaire's branch sets
notaire's `infra` pointer and the pins in its `AGENTS.md` and `MULTI-TEAM-CONTRACT.md` to that
commit's SHA (tag `infra-v1.1.1` named, created by the Owner after merge) → `CHANGELOG.md` entry.

## Write set

- `scripts/ensure-actuator-credentials.sh`
- `scripts/ensure-mfa-encryption-key.sh`
- `scripts/validate-manifests.sh`
- `scripts/resilience-check.sh`
- `tests/**`
- `verify.sh`
- `CHANGELOG.md`
- `.aisdlc/changes/gate-closed-in-tmpdir.md`

## Open questions

- [not blocking] `scripts/resilience-check.sh` needs Docker and is not run closed in; only its temp paths are changed and checked statically.
