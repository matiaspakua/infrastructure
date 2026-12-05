# Infrastructure

**Release pin:** `infra-v1.0.3` — Notaire consumes this tag (or the matching commit SHA).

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

## Layout

```text
observability/   Prometheus, Grafana, Loki/Promtail, SonarQube, Homer (compose)
deploy/          Kubernetes (Kustomize) base + staging overlay, shared nginx.conf
performance/k6   load test
scripts/         start-infra, check-infra, render-system, run-sonar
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
