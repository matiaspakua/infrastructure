# Infrastructure

**Release pin:** `infra-v1.0.1` — Notaire consumes this tag (or the matching commit SHA).

Multi-system observability and operations stack: Prometheus, Grafana, Loki,
Tempo, OpenTelemetry Collector, SonarQube, Homer, Kustomize helpers and k6.

Adopting applications (for example [Notaire](https://github.com/matiaspakua/notaire))
consume this repository as a git submodule and **publish** a system descriptor
plus runtime metrics, logs and traces. See [docs/SYSTEM-CONTRACT.md](docs/SYSTEM-CONTRACT.md).

## Four repositories

- **notaire** adopts this product at `infra/`, publishes `ops/system.yaml`, and
  publishes the application metrics, logs, and traces.
- **infrastructure** is this repository and provides the observability and
  operations stack.
- **notaire-security** is the security product, adopted by Notaire at `security/`.
- **notaire-testing** provides reusable, SHA-pinned testing workflows.

## Guides

| Guide | Answers |
|-------|---------|
| [SYSTEM-CONTRACT](docs/SYSTEM-CONTRACT.md) | How a system connects and what it must publish |
| [PREPARATION](docs/PREPARATION.md) | What do I need installed and running first? |
| [CONFIGURATION](docs/CONFIGURATION.md) | Which variables and config files do I set? |
| [DEFINITION](docs/DEFINITION.md) | What is defined here, and how does it couple to the application? |
| [OPERATION](docs/OPERATION.md) | How do I start, check, deploy, troubleshoot and roll back? |

## Layout

```text
observability/   Prometheus, Grafana, Loki/Promtail, SonarQube, Homer (compose)
deploy/          Kubernetes (Kustomize) base + staging overlay, shared nginx.conf
performance/k6   load test
scripts/         start-infra, check-infra, render-system, run-sonar
systems/         descriptor schema + example fixture
docs/            guides + system contract
```

## Quick start

```bash
# 1) start the application from ${NOTAIRE_APP_ROOT}; it creates the descriptor network
# 2) once
cp .env.example .env
# 3) descriptor (Notaire: ops/system.yaml) + observability stack
bash scripts/start-infra.sh
bash scripts/check-infra.sh
```

Open http://localhost:8888 (Homer).

## Verify

```bash
pip install pyyaml
bash verify.sh
```
