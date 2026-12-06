# Infrastructure

**Release pin:** `infra-v1.1.0` — Notaire 0.12.0 consumes this tag (or the matching commit SHA). `infra-v1.0.3` remains the previous pin.

Multi-system observability and operations stack: Prometheus, Grafana, Loki,
Tempo, OpenTelemetry Collector, SonarQube, Homer, Kustomize helpers and k6.

Adopting applications (for example [Notaire](https://github.com/matiaspakua/notaire))
consume this repository as a git submodule and **publish** a system descriptor
plus runtime metrics, logs and traces. See [docs/SYSTEM-CONTRACT.md](docs/SYSTEM-CONTRACT.md).

## Guides

| Guide | Answers |
|-------|---------|
| [SYSTEM-CONTRACT](docs/SYSTEM-CONTRACT.md) | How a system connects and what it must publish |
| [PREPARATION](docs/PREPARATION.md) | What do I need installed and running first? |
| [CONFIGURATION](docs/CONFIGURATION.md) | Which variables and config files do I set? |
| [DEFINITION](docs/DEFINITION.md) | What is defined here, and how does it couple to the application? |
| [OPERATION](docs/OPERATION.md) | How do I start, check, deploy, troubleshoot and roll back? |
| [ENVIRONMENTS](docs/ENVIRONMENTS.md) | Local compose, cloud compose, production compose, staging and prod overlays |
| [CONFIG-SECRET-MATRIX](docs/CONFIG-SECRET-MATRIX.md) | Which credential lives in which runtime |
| [SLO](docs/SLO.md) | SLIs, the CU74 thresholds, and which alert pages |
| [ALERT-RUNBOOKS](docs/ALERT-RUNBOOKS.md) | One response per Prometheus alert |

## Layout

```text
observability/   Prometheus, Grafana, Loki/Promtail, SonarQube, Homer (compose)
deploy/          Kubernetes (Kustomize) base + staging and prod overlays, shared nginx.conf
performance/k6   load test (K6_PROFILE=smoke or load)
scripts/         start-infra, check-infra, validate-manifests, resilience-check, render-system, run-sonar
systems/         descriptor schema + example fixture
docs/            guides + system contract
```

## Quick start (adopter with submodule at `infra/`)

```bash
# 1) application compose creates the Docker network named in ops/system.yaml
bash workspace/stack/start.sh
# 2) once
cp infra/.env.example infra/.env
# 3) descriptor (Notaire: ops/system.yaml) + observability stack
bash infra/scripts/start-infra.sh
bash infra/scripts/check-infra.sh
```

Open http://localhost:8888 (Homer).

## Verify

```bash
pip install pyyaml
bash verify.sh
```

Measured runs are written under [docs/reports/](docs/reports/). The 2026-12-06
validation and the k6 capacity baseline are the current ones.
