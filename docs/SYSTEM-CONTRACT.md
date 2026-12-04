# System contract

This repository is a **multi-system** infrastructure product: observability,
quality tooling, Kustomize helpers and load-test assets that manage one or more
application systems.

An adopting repository (for example Notaire) does not push configuration into
this git history for every change. It **publishes**:

1. A **system descriptor** YAML file (default path in the adopter: `ops/system.yaml`).
2. **Runtime signals** the stack already understands: Prometheus scrape targets,
   Docker logs via Promtail, OTLP metrics/traces to the collector, and health
   endpoints for blackbox probes.

## Descriptor

Point `SYSTEM_DESCRIPTOR` at the adopter file (or use the fixture
`systems/fixtures/example.yaml` for local product tests). Validate and render:

```bash
export SYSTEM_DESCRIPTOR=/path/to/ops/system.yaml
python3 scripts/render-system.py
# writes observability/generated/system.env and system-summary.json
```

Schema: [`systems/schema.json`](../systems/schema.json).

Required fields: `system.id`, `system.display_name`, `network.external_name`,
at least one `scrape` job, and `otel.endpoint` plus `otel.resource_attributes.service.namespace`.

## Runtime signals

| Signal | How the system publishes it | How this stack consumes it |
|--------|-----------------------------|----------------------------|
| Metrics | Actuator /app metrics endpoints on the app network | Prometheus scrape jobs (descriptor + bundled example config) |
| Logs | JSON on container stdout | Promtail → Loki |
| Traces / OTLP metrics | OTLP to the collector endpoint in the descriptor | OTel Collector → Tempo / Prometheus |
| Health | Unauthenticated readiness/liveness URLs | Blackbox probes |

The application compose must create the Docker network named in
`network.external_name` before `scripts/start-infra.sh` runs. Override with
`NOTAIRE_APP_NETWORK` / `APP_NETWORK` only for emergencies; prefer the descriptor.

## Adopter checklist

1. Add this repository as a git submodule (Notaire: path `infra/`).
2. Commit `ops/system.yaml` matching the running compose identity.
3. Set `SYSTEM_DESCRIPTOR`, or set `NOTAIRE_APP_ROOT`; start scripts otherwise
   detect a parent that publishes `ops/system.yaml`.
4. Keep emitting OTLP/logs/metrics; do not embed secrets in the descriptor.
