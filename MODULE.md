# Infrastructure

**Purpose:** Observability (Prometheus, Grafana, Loki), SonarQube, Kubernetes manifests and the k6 load test.

**Verify:** `bash verify.sh` from this repository root (also works from an adopter's `infra/` checkout).

## Contract (what other modules may rely on)

- Compose stack under `observability/`; Kustomize base and staging overlay
- Drill-down dashboards `notaire-infra-resources`, `notaire-frontend`, `notaire-observability-health`, `notaire-traces`
- Overview dashboards `notaire-stack-status` (whole stack) and `notaire-status` (Notaire only)
- Specialist dashboards `notaire-backend`, `notaire-postgres`, `notaire-auth`, `notaire-logs`, `notaire-quality` (SonarQube probes + load guide)
- Packaged SEMVER on Micrometer `version` tag and overview/backend Product version panels (#1707)
- Local Grafana/SonarQube: anonymous browse (Grafana Admin, Sonar `forceAuthentication=false`), ports bound to `127.0.0.1`; production/Kustomize stay authenticated.

## Seams (what this module reads from outside)

- `NOTAIRE_APP_ROOT`: optional adopter checkout; a parent with `ops/system.yaml` is auto-detected
- `SYSTEM_DESCRIPTOR`: explicit system descriptor, otherwise adopter descriptor then fixture
- `SECURITY_REPORTS_DIR` and `INFRA_ENV_FILE`: optional local-directory overrides
- Backend image/container names, Actuator and metrics endpoints, and descriptor Docker network

## Must not

- Contain application code
- Hard-code credentials (they live in the git-ignored `.env`)

Notaire's module manifest is maintained at its
[repository URL](https://github.com/matiaspakua/notaire/blob/main/workspace/modules.yaml).
