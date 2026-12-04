# Make notaire-security standalone, documented, verified, and agent-ready (infrastructure share)

Issue: #NT-5 (factory intent; no GitHub issue number was supplied)

## Why

NT-5 makes the `notaire-security` repository standalone, documented, verified and agent-ready. The full plan is in
`notaire/.aisdlc/changes/notaire-security-standalone.md` (copied to `notaire-security/.aisdlc/changes/`).
This record exists because the factory runs `aisdlc gate plan` in every repository of the line.

## Scope decision

NT-5 remains scoped to notaire-security. The notaire pre-push failure at the supplied base and
missing satellite pre-push gate declarations remain baseline, out of scope; related notaire
preflight work is assigned to NT-3/NT-7. Do not edit preflight scripts or pre-push gate declarations,
and do not skip or weaken pre-push gates.

## What changes

Nothing in infrastructure except this record and the minimal `.aisdlc/aisdlc.toml` profile that holds the plan gate
(byte-identical to the profile NT-4 adds, so the branches do not conflict).

## Acceptance scenarios

1. WHEN NT-5 is built THEN the infrastructure diff contains only `.aisdlc/**`.
2. WHEN `verify.sh` runs in infrastructure THEN it exits 0, the same as at the base.

## Test plan

| Scenario | Test | Level |
|---|---|---|
| 1 | `git diff --name-only <base> -- . ':!.aisdlc'` is empty (review check) | command |
| 2 | `verify.sh` (existing suite, unchanged) | command |

## Traceability

| Item | Reference |
|---|---|
| Intent | NT-5 (factory), vault key `4af95565-NT-5` |
| Full plan | `notaire/.aisdlc/changes/notaire-security-standalone.md` |
| Commits / PR | Filled by the factory at deliver |
