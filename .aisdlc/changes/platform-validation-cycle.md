# Platform validation cycle (issue #9)

## Why

Notaire 0.12.0 is pinned to this repository, and the operating set stopped at a
staging overlay plus local compose. Production had no overlay, cloud host
networking had no infra companion, alert rules had no per-alert runbook, and
there was no checked-in place for a measured validation report.

## What changes

- `docs/ENVIRONMENTS.md` and `docs/CONFIG-SECRET-MATRIX.md` describe local
  compose, cloud compose, production compose, and the staging and prod overlays.
- `deploy/kustomize/overlays/prod` pins the same 0.12.0 images as staging with
  `environment=production`.
- `observability/docker-compose.cloud.yml` publishes the collector on loopback
  and maps application DNS names to `host-gateway`. `INFRA_CLOUD=1` selects it.
- `docs/SLO.md` and `docs/ALERT-RUNBOOKS.md` list every current alert.
- `scripts/validate-manifests.sh` runs kustomize and kubeconform.
- `scripts/resilience-check.sh` restores a PostgreSQL dump and restarts the API
  and the database.
- `performance/k6/load-test.js` gains `K6_PROFILE=smoke` beside the CU74 load
  profile. Thresholds stay `p(95)<2000` and `rate<0.01`.
- `docs/reports/` receives the dated report after the commands run.
- The README pin moves to `infra-v1.1.0` for the Notaire 0.12.0 line.

## Acceptance scenarios

1. WHEN `bash verify.sh` runs THEN `tests/test_platform_cycle.py` passes, including kubeconform when the binary is installed.
2. WHEN every alert name is read from the two rule files THEN `docs/ALERT-RUNBOOKS.md` has a heading for it and `docs/SLO.md` names it.
3. WHEN `K6_PROFILE=smoke` and `K6_PROFILE=load` run against a healthy API THEN both honor the CU74 thresholds and the report copies the k6 summary figures.
4. WHEN the application containers are up THEN `bash scripts/resilience-check.sh` restores `flyway_schema_history` into a side database and the API returns UP after each restart.
5. WHEN the report is read THEN every number in it was printed by a command in the same change, and no estimated figure is present.

## Test plan

| Scenario | Proof | Where |
|---|---|---|
| 1 | `python3 tests/test_platform_cycle.py` inside `bash verify.sh` | infrastructure |
| 2 | `SloRunbookTest` | `tests/test_platform_cycle.py` |
| 3 | `k6 run -e K6_PROFILE=smoke` and `K6_PROFILE=load` | host with the stack |
| 4 | `bash scripts/resilience-check.sh` | host with the stack |
| 5 | `docs/reports/` file cites the command output | infrastructure |

## Traceability

| Item | Reference |
|---|---|
| Issue | #9 |
| Use cases | CU74 (k6 thresholds), CU77 (deploy and observability) |
| Notaire release | v0.12.0 |
| Previous pin | `infra-v1.0.3` (`aaab5b1`) |
| Cloud OTEL gap in the application repo | notaire #2544 |
| API RSS above the CU74 300 MB line | notaire #2549 |
| `start.sh` exit 1 on the cold boot | notaire #2550 |
| Release tag | `infra-v1.1.0` after this change is on main |
