# Infrastructure agent reference

## Authority and scope

This repository is a standalone Notaire infrastructure product. For work made
for Notaire, the adopter's [CONSTITUTION.md](https://github.com/matiaspakua/notaire/blob/main/CONSTITUTION.md) and
[AGENTS.md](https://github.com/matiaspakua/notaire/blob/main/AGENTS.md) govern; this file does not contradict them. Do not
add application code or credentials here.

Use tests first, Conventional Commits, and never commit directly to `main`.
The matching Notaire `infra/` release pin is `infra-v1.0.1`.

## Verify

From this repository root, install PyYAML and run `bash verify.sh`. It supports
both a standalone checkout and an `infra/` checkout beneath an adopter that
publishes `ops/system.yaml`.

## Seams

| Name | Contract |
| --- | --- |
| `NOTAIRE_APP_ROOT` | Explicit application checkout; otherwise a parent with `ops/system.yaml` is used. |
| `SYSTEM_DESCRIPTOR` | Explicit descriptor; otherwise the adopter descriptor or `systems/fixtures/example.yaml`. |
| `SECURITY_REPORTS_DIR` | Security report directory; defaults inside this repository. |
| `INFRA_ENV_FILE` | Optional environment-file override. |
| Actuator and metrics | Adopter publishes the descriptor's endpoints and credentials. |
| Docker network | Adopter creates the descriptor's external network before the stack starts. |
