# Make infrastructure standalone, documented, verified, and agent-ready

Issue: #NT-4 (factory intent NT-4, child of NT-2; there is no GitHub issue for it, see Open questions)

## Why

NT-2's assessment (`notaire/docs/300-development/REPO-SPLIT-ASSESSMENT.md`, ADR-S4) gives NT-4 the
infrastructure share of the four-repository split. `infrastructure` still describes itself as the `infra/`
folder of a monorepo, and part of its own check suite never runs. Measured at the bases (infrastructure
`a00954720ef8`, tagged `infra-v1.0.1`; notaire `f867dde6dccb`):

- **Broken paths.** Run from notaire,
  the Notaire broken-path checker with its three sibling repositories
  exits 1 (`summary: 253 finding(s)`, 0.55 s). **19** of these findings are under `infrastructure/`:
  - `MODULE.md:5`: stale monorepo verification commands.
  - `MODULE.md:25`: link `../workspace/modules.yaml`.
  - `deploy/kustomize/README.md:4`: link `../../docker-compose.prod.yml`.
  - `docs/CONFIGURATION.md:67`: link to notaire `ADR-017`. `docs/CONFIGURATION.md:68`:
    `security/tests/test_image_pins_and_dependabot.py`.
  - `docs/DEFINITION.md:5`, `:6`: links to notaire `sad.md` and `ADR-016`. `docs/DEFINITION.md:81`:
    `workspace/stack/start.sh`.
  - `docs/INCIDENT-RUNBOOK.md:15,16,22,27,28,63,64`: `workspace/stack/start.sh`,
    `infra/scripts/check-infra.sh` and `infra/scripts/verify-signals.sh`.
  - `docs/OPERATION.md:96`: `infra/tests/test_obs_dashboard_wiring.py` and `infra/verify.sh`.
    `docs/OPERATION.md:204`: `workspace/stack/start.sh`.
- **The adopter seam is guessed, not declared.** `tests/_layout.py` calls the parent folder the adopter
  when that folder holds a `docker-compose.yml`. `scripts/common.sh:10` defaults the application to
  `$INFRA_DIR/..`, through `NOTAIRE_APP_DIR`, a name no other repository uses. notaire-testing already uses
  `NOTAIRE_APP_ROOT` for the same job. `observability/docker-compose.yml:29` and `.env.example:43` default
  `SECURITY_REPORTS_DIR` to `../../reports/security`, a path outside the repository. Both escapes are
  allowed only by the `INFRA_ROOT_ENV_FALLBACK` exemption marker in `tests/test_infra_standalone.py:73`.
- **`verify.sh` skips 6 of the 27 test files.** It lists 21 files by hand. Nothing runs
  `test_grafana_panel_proof`, `test_incident_runbook`, `test_postgres_grafana_panels_1746`,
  `test_prometheus_actuator_credentials`, `test_prometheus_live` or `test_sonar_legacy_inventory`. Run by
  hand, two of them fail standalone:
  - `test_postgres_grafana_panels_1746` errors twice: it reads
    `infrastructure/infra/observability/...` (an `infra/` prefix assumption) and
    `infrastructure/backend-api/.../db/migration`, which lives in notaire.
  - `test_sonar_legacy_inventory.test_inventory_doc_exists` fails: it needs notaire's
    `docs/300-development/SONAR-LEGACY-VULN-INVENTORY.md`.
- **Standalone runs skip what they cannot check.** `bash verify.sh` passes standalone (2.0–6.8 s
  wall; the Docker `promtool`/`amtool` run in `test_alertmanager` takes most of it), but skips 41
  tests. It starts 21 Python interpreters, one per file. The as-submodule mode (`notaire/infra/`)
  is never run: the gitlink in the notaire worktree is uninitialised, and no CI job checks it.
- **CI hides a failure.** In `.github/workflows/ci.yml`, the Kustomize fallback ends in `|| true`, so a
  broken base passes. CI has no Markdown lint and no as-submodule job.
- **Stale docs.** `README.md:3` pins `infra-v1.0.0`, but HEAD is tagged `infra-v1.0.1`, and notaire's
  `AGENTS.md` pins `infra-v1.0.1`. `MODULE.md` is titled `# infra` and gives only monorepo commands. The
  repository has no `AGENTS.md` and no Markdown lint configuration.

## What changes

The infrastructure implementation described below is already present in earlier NT-4 branch commits. This corrective
plan treats items 1–4 as the as-built contract to verify, not as permission to edit infrastructure source, tests,
documentation or configuration. The corrective write set is limited to this plan and the two satellite profiles;
`infrastructure/.github/workflows/ci.yml` and all infrastructure implementation files remain unchanged.

1. **One declared adopter seam.**
   - `NOTAIRE_APP_ROOT` is the path to the application checkout, the same name notaire-testing uses.
   - It is resolved in one place for Python (`tests/_layout.py`) and one place for shell
     (`scripts/common.sh`), in this order:
     1. The variable, when it is set.
     2. Otherwise the parent folder, when that folder publishes `ops/system.yaml` (the descriptor seam the
        infrastructure already consumes).
     3. Otherwise none: a standalone run.
   - The `docker-compose.yml` sniff goes. So does the `$INFRA_DIR/..` default, and with it
     `NOTAIRE_APP_DIR`.
   - `SYSTEM_DESCRIPTOR` keeps its order: the variable, then `$NOTAIRE_APP_ROOT/ops/system.yaml`, then
     `systems/fixtures/example.yaml`.
   - `SECURITY_REPORTS_DIR` defaults to a folder inside the repository
     (`observability/generated/security-reports`, git-ignored). `common.sh` derives it from
     `$NOTAIRE_APP_ROOT/reports/security` when an adopter is found.
   - The `INFRA_ROOT_ENV_FALLBACK` marker and its exemption are deleted: nothing escapes the repository
     any more.
2. **`verify.sh` runs every test, once.**
   - It exports `NOTAIRE_APP_ROOT` as resolved above, like `notaire-testing/verify.sh`.
   - It runs `python3 -m unittest discover -s tests -t tests -p 'test_*.py'`, one interpreter, in place of
     the 21 hand-listed calls. The 6 files it skipped now run too.
   - Every test that reads an adopter file resolves the file through `_layout.APP_ROOT` and skips with a
     named reason when no adopter is found. `test_postgres_grafana_panels_1746` (`infra/` prefix) and
     `test_sonar_legacy_inventory` are fixed this way.
   - `test_alertmanager` checks for Docker once per process, not once per tool call.
3. **Docs and module contract describe the split.** These files change: `README.md`, `MODULE.md`,
   `docs/*.md`, `deploy/kustomize/README.md` and `.env.example`.
   - A command for this repository is written relative to its root: `bash verify.sh`,
     `bash scripts/check-infra.sh`.
   - A command or file in notaire is written through the seam (`"${NOTAIRE_APP_ROOT}/workspace/stack/start.sh"`)
     or as a GitHub URL (ADR-016, ADR-017, `sad.md`, `workspace/modules.yaml`). The same goes for
     notaire-security (`tests/test_image_pins_and_dependabot.py`).
   - A short "Four repositories" section in `README.md` names notaire (adopter; it publishes
     `ops/system.yaml` and the metrics), infrastructure (this repository, gitlink `infra/`),
     notaire-security (gitlink `security/`) and notaire-testing (pinned through reusable workflows).
   - The release pin becomes `infra-v1.0.1`.
   - `MODULE.md` gets a title and a verify line that hold in both modes, plus a "Seams" list with
     `NOTAIRE_APP_ROOT`, `SYSTEM_DESCRIPTOR`, `SECURITY_REPORTS_DIR`, `INFRA_ENV_FILE`, the
     Actuator/metrics endpoints and the Docker network named in the descriptor.
   - `.markdownlint-cli2.jsonc` (new) is copied from notaire's, so both repositories lint alike.
4. **`AGENTS.md` (new).** It covers:
   - Authority: notaire's `CONSTITUTION.md` governs changes made for Notaire, and this file never
     contradicts it; this repository is a product of its own.
   - The module's purpose and its must-nots (no application code, no credentials).
   - The verify command and the two modes.
   - The seam table.
   - The release pin, which must equal the `infra/` row of notaire's `AGENTS.md`.
   - Where Notaire's rules apply: Conventional Commits, tests first, no direct commits to `main`.

   It stays short: an always-loaded file, kept far under notaire's 8k-token budget.
5. **CI remains unchanged.** Do not edit `infrastructure/.github/workflows/ci.yml` in this correction.
   Standalone and submodule behavior is checked directly by the verification commands below.
6. **AI-SDLC profiles.** Keep infrastructure's existing profile unchanged. Preserve the plan gate in
   `notaire-security/.aisdlc/aisdlc.toml` and `notaire-testing/.aisdlc/aisdlc.toml`, and add a `pre-push`
   gate running `aisdlc change check` to each. Update both satellite records to describe the gate addition.

No notaire product code changes; this record and the scaffolded flat OpenSpec record are plan outputs only.

## Acceptance scenarios

1. WHEN the broken-path checker runs from notaire with `--repo infrastructure=../infrastructure` THEN it
   reports no `infrastructure/…` finding: none `missing` and none `unresolved`.
2. WHEN `bash verify.sh` runs in a standalone infrastructure clone, with `NOTAIRE_APP_ROOT` unset and no
   `ops/system.yaml` in the parent folder THEN it exits 0. Every skipped test names the adopter file it
   needs, and no test reads a path outside the repository.
3. WHEN infrastructure is checked out at `notaire/infra/` (the parent publishes `ops/system.yaml`) and
   `bash verify.sh` runs from the `infra/` checkout THEN it exits 0. The adopter-only tests run, so the as-submodule skip count
   is strictly lower than the standalone count.
4. WHEN `NOTAIRE_APP_ROOT` is set THEN `_layout.py` and `common.sh` both use it, whatever the parent folder
   holds. WHEN it is unset THEN both fall back to a parent that publishes `ops/system.yaml`, or else to
   standalone. Python and shell resolve every combination the same way.
5. WHEN `SYSTEM_DESCRIPTOR` is unset THEN `common.sh` uses `$NOTAIRE_APP_ROOT/ops/system.yaml` when an
   adopter is found, and `systems/fixtures/example.yaml` otherwise.
6. WHEN any tracked `.sh`, `.yml`, `.yaml`, `.py` or `.md` file is scanned THEN it holds no `../` path that
   leaves the repository and no `infra/`-prefixed or notaire-relative path to a file. Paths through
   `${NOTAIRE_APP_ROOT}` and URLs are allowed. No exemption marker exists.
7. WHEN `verify.sh` runs THEN it runs every `tests/test_*.py` file. Each test runs, skips with a reason, or
   fails, and none is left out.
8. WHEN `AGENTS.md` is read THEN it exists, links notaire's `CONSTITUTION.md` and `AGENTS.md`, names
   `bash verify.sh`, `NOTAIRE_APP_ROOT` and `SYSTEM_DESCRIPTOR`, and every repository path it names exists.
   WHEN an adopter is found THEN its release pin equals the `infra/` pin in `$NOTAIRE_APP_ROOT/AGENTS.md`.
9. WHEN `README.md`, `MODULE.md` and `docs/*.md` are read THEN they name the four repositories and how
   infrastructure is consumed, and the README pin equals the `AGENTS.md` pin.
10. WHEN `npx --yes markdownlint-cli2 "**/*.md"` runs in infrastructure with the new configuration THEN it
    exits 0.
11. WHEN the corrective change is compared with its starting state THEN no infrastructure implementation file
    or `infrastructure/.github/workflows/ci.yml` has changed.
12. WHEN `aisdlc gate pre-push` runs in notaire-security THEN it invokes `aisdlc change check` and exits 0,
    rather than failing with “no gates declared”.
13. WHEN `aisdlc gate pre-push` runs in notaire-testing THEN it invokes `aisdlc change check` and exits 0,
    rather than failing with “no gates declared”.

## Test plan

Infrastructure tests below are regression evidence for the already-present implementation; do not change
infrastructure test files in this correction. For changed test files, run only those files with a five-minute
limit. The missing satellite gates are reproduced and verified by running `aisdlc gate pre-push` in each repo.

| Scenario | Test (level) | File |
|---|---|---|
| 1 | `test_markdown_has_no_monorepo_paths` (repository scan: links, plus `bash`/`python3` calls in Markdown resolve inside the repository, or go through `${NOTAIRE_APP_ROOT}` or a URL); also the checker command gate below | `tests/test_split_topology.py` |
| 2, 3 | `test_verify_standalone_in_clean_clone` and `test_verify_as_submodule_under_adopter` (integration: `git clone` this repository into a temp dir, once alone and once under a temp parent that holds `ops/system.yaml`; run `bash verify.sh`; compare skip counts) | `tests/test_verify_modes.py` |
| 4 (I1) | `test_app_root_resolution_matrix` (all 2×2×2 cases: variable set or not × parent publishes `ops/system.yaml` or not × parent has `docker-compose.yml` or not; `_layout` and `common.sh` give the same answer, and the compose file never decides) | `tests/test_app_root_seam.py` |
| 5 | `test_system_descriptor_follows_app_root` | `tests/test_system_descriptor.py` (extended) |
| 6 (I2) | `test_infra_does_not_reference_paths_outside_itself` (Markdown and `.py` added; exemption marker removed) and `test_no_infra_prefixed_paths` | `tests/test_infra_standalone.py` (extended) |
| 7 (I3) | `test_verify_runs_every_test_file` (discovered test ids equal every `tests/test_*.py`) | `tests/test_verify_modes.py` |
| 7, bug B2 | `test_postgres_panels_resolve_without_infra_prefix` | `tests/test_postgres_grafana_panels_1746.py` |
| 7, bug B3 | `test_inventory_doc_skips_without_adopter` | `tests/test_sonar_legacy_inventory.py` |
| 8 | `test_agents_md_contract` and `test_agents_pin_matches_adopter` (adopter only, named one-mode test) | `tests/test_agents_md.py` |
| 9, bug B5 | `test_docs_name_four_repositories` and `test_readme_pin_matches_agents` | `tests/test_split_topology.py` |
| 10 | `npx --yes markdownlint-cli2 "**/*.md"` (command gate) | `.markdownlint-cli2.jsonc` |
| 11 | `git diff --name-only ff4e252feab0364a6777ae4803d8af5b277c6eb6 -- . ':!.aisdlc/**'` is empty | command |
| 12, bug B7 | `test_pre_push_gate_declared` (`aisdlc gate pre-push` fails before the profile fix, passes after) | `notaire-security/.aisdlc/aisdlc.toml` |
| 13, bug B7 | `test_pre_push_gate_declared` (`aisdlc gate pre-push` fails before the profile fix, passes after) | `notaire-testing/.aisdlc/aisdlc.toml` |

Command gates the build must keep green and report with their output:

- `cd infrastructure && bash verify.sh`: exit 0; also report the skip count.
- As a submodule: clone infrastructure into an adopter worktree with an `ops/system.yaml` descriptor,
  then run its verifier: exit 0; also report the
  skip count.
- The Notaire broken-path checker reports zero infrastructure findings.
- `cd infrastructure && npx --yes markdownlint-cli2 "**/*.md"`: exit 0. If npm cannot be reached, record
  the exact error and do not count the check as passed.
- `aisdlc gate plan` in notaire, infrastructure, notaire-security and notaire-testing.
- `aisdlc gate pre-push` in notaire-security and notaire-testing: exit 0 and report the change-record check.
- The unchanged notaire-security and notaire-testing verifiers pass.
- Compare the infrastructure worktree against `ff4e252feab0364a6777ae4803d8af5b277c6eb6`: no implementation or CI paths differ.

## Write set

- `notaire/docs/openspec/changes/infrastructure-standalone.md` (scaffolded plan record)
- `notaire/.aisdlc/changes/infrastructure-standalone.md` (plan)
- `infrastructure/.aisdlc/changes/infrastructure-standalone.md` (plan copy; profile and implementation unchanged)
- `notaire-security/.aisdlc/aisdlc.toml` and `.aisdlc/changes/infrastructure-standalone.md`
- `notaire-testing/.aisdlc/aisdlc.toml` and `.aisdlc/changes/infrastructure-standalone.md`

## Engineering rules at stake (for the build and the review)

- **Slow path (rule 1).** The correction adds only one existing check (`aisdlc change check`) to each
  satellite pre-push stage. Measure `time aisdlc gate pre-push` before and after in both repos; do not make
  the infrastructure verifier slower. Earlier feedback reported a 30-minute `verify.sh` run: for this
  correction run only changed test files with a five-minute limit; the required standalone/submodule
  verification remains an acceptance gate.
- **Code that can go (rule 2).** No implementation code is in the correction write set, so there is no
  dead code to remove. The only functional additions are the two necessary `pre-push` gate entries; report
  their added/removed line counts.
- **Bugs to pin (rule 3).** B7: both satellite profiles lack a `pre-push` gate and `aisdlc gate pre-push`
  exits 2 (“no gates declared”). The named test is `test_pre_push_gate_declared`, exercised by that command
  before and after the profile change.
- **Invariants (rule 4).** I1: each repository profile that participates in NT-4 declares at least one
  pre-push gate. Prove the finite four-repository set by running `aisdlc gate pre-push` in notaire,
  infrastructure, notaire-security and notaire-testing. I2: no infrastructure implementation path or
  `infrastructure/.github/workflows/ci.yml` changes in this correction; verify against
  `ff4e252feab0364a6777ae4803d8af5b277c6eb6`. Existing adopter-root, path-containment, complete-test-discovery
  and documentation-pin invariants remain regression conditions for the existing infrastructure implementation.

## Traceability

| Item | Reference |
|---|---|
| Intent | NT-4 (factory), vault key `4af95565-NT-4`; parent NT-2 (`REPO-SPLIT-ASSESSMENT.md`, ADR-S4) |
| Prior work | #1179 (infra standalone folder), #2512 (infra extract), ADR-026 (module manifest), NT-2 checker `workspace/sdlc/check-broken-paths.py` |
| Scenarios → tests | Test plan table above |
| Base commits | notaire `f867dde6dccb` (NT-2 delivered), infrastructure `a00954720ef8` (`infra-v1.0.1`), notaire-security `654c7512cfb0`, notaire-testing `9ee236dbc851` |
| Commits / PR / release | Filled by the factory at deliver; a release after the merge would be `infra-v1.0.2` (Owner decides) |

## Open questions

- [not blocking] NT-4 has no GitHub issue number or Use Case in this brief. Keep `NT-4` as the supplied
  factory intent identifier; do not invent either value. An Owner may provide a real issue/Use Case if a
  full Notaire OpenSpec proposal is later required.
- [not blocking] The assessment reported the Kustomize `|| true` issue, but the correction explicitly keeps
  infrastructure CI unchanged. Track any desired CI repair outside this correction.
