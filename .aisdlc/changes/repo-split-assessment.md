# Assess the four-repository split (infrastructure: measured, not changed)

Issue: #NT-2 (factory intent NT-2; no GitHub issue exists for it, see the notaire record's Open questions)

## Why

Intent NT-2 audits the split of the Notaire system into four repositories (notaire, infrastructure,
notaire-security, notaire-testing) and publishes the result in notaire. infrastructure is one of the four:
the observability and deployment stack, a git submodule of notaire at `infra/`. The full plan, with its checker, report, scenarios and tests, is the notaire change record
`notaire/.aisdlc/changes/repo-split-assessment.md`. This record covers only what NT-2 does in infrastructure.

Measured at base `a00954720ef8`: `bash verify.sh` exits 0 standalone with skipped=41. The intent's author saw
skipped=0 when the same suite runs as part of notaire. A test that runs in only one of the two
modes is not checked in the other.

## What changes

- No product, test or workflow file of infrastructure changes. NT-2 reads infrastructure and measures it: its `bash verify.sh`
  output, its skip count in both modes, its pin in notaire (gitlink `infra` → `a00954720ef8`, equal to the base) and every path it references. The
  broken-path checker `notaire/workspace/sdlc/check-broken-paths.py --repo infrastructure=../infrastructure` scans it.
- The findings go into `notaire/docs/300-development/REPO-SPLIT-ASSESSMENT.md`, each with `file:line`
  and a child intent. Fixes belong to that child intent (NT-4 infrastructure), not to NT-2.
- This plan stage adds only this record and `.aisdlc/aisdlc.toml`, the minimal profile that makes
  `aisdlc gate plan` runnable here. The factory's setup could not scaffold it (`aisdlc init` ran without
  `--name`).

## Acceptance scenarios

1. WHEN `aisdlc gate plan` runs in infrastructure THEN it finds `.aisdlc/aisdlc.toml` and passes on this record.
2. WHEN NT-2 is delivered THEN `git diff a00954720ef8 -- . ':!.aisdlc'` in infrastructure is empty: nothing outside
   `.aisdlc/` changes.
3. WHEN `bash verify.sh` runs in infrastructure after NT-2 THEN it exits 0, as at the base, and the report records its
   exact command, output and skip count.
4. WHEN the report's skip table is read THEN infrastructure has a standalone count (41 at the base) and an
   as-submodule count (seen: 0), and every test that runs in only one mode is named.
5. WHEN the checker scans infrastructure THEN every finding in infrastructure appears in the report with `file:line` and maps to
   the infrastructure child intent or to `cross-repo-refs`, or it is a follow-up with a reason.

## Test plan

| Scenario | Proof | Where |
|---|---|---|
| 1 | `aisdlc gate plan` (plan gate, exit 0) | infrastructure |
| 2 | `git diff --stat a00954720ef8 -- . ':!.aisdlc'` is empty (review check) | infrastructure |
| 3 | `bash verify.sh` exits 0 (the repository's test command, unchanged) | infrastructure |
| 4 | `test_skip_table_has_both_modes_per_satellite` | `notaire/docs/tests/test_repo_split_assessment.py` |
| 5 | `test_every_finding_has_file_line_and_one_child_intent`, plus the checker tests in `notaire/workspace/tests/test_check_broken_paths.py` | notaire |

No new test lives in infrastructure, because NT-2 adds no behaviour here. The tests that prove scenarios 4 and 5 are
written first in notaire, as its record's test plan says.

## Traceability

| Item | Reference |
|---|---|
| Intent | NT-2 (factory), vault key `4af95565-NT-2` |
| Full plan | `notaire/.aisdlc/changes/repo-split-assessment.md` |
| Base commit | infrastructure `a00954720ef8` |
| Pin in notaire | gitlink `infra` → `a00954720ef8`, equal to the base |
| Child intent for fixes | NT-4 infrastructure (mapping assumed until confirmed; see the notaire record) |
| Commits / PR / release | Filled by the factory at deliver. |
