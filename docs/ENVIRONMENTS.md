# Environments

How each runtime reaches Notaire 0.12.0. Credentials are in
[CONFIG-SECRET-MATRIX](CONFIG-SECRET-MATRIX.md). Day-to-day commands stay in
[OPERATION](OPERATION.md).

The application checkout is the parent of this repository when it is the
`infra/` submodule. Commands below use that layout (`infra/...` from the
Notaire root). From a standalone clone, drop the `infra/` prefix and set
`NOTAIRE_APP_DIR` to the Notaire checkout.

## Local compose

Bridge network `notaire_notary-network` (project name `notaire`). Application
containers and the observability stack resolve each other by container name.

| Piece | File | What it runs |
|-------|------|----------------|
| Application | `docker-compose.yml` | PostgreSQL 16, backend, frontend, pgAdmin. `bash workspace/stack/start.sh` |
| Observability | `infra/observability/docker-compose.yml` | Prometheus, Grafana, Loki, Promtail, Tempo, the OTel collector, Alertmanager, exporters, Homer, SonarQube. `bash infra/scripts/start-infra.sh` |
| Both | | `bash workspace/stack/start-all.sh` |

On a nested Docker host, a user-defined bridge can resolve container DNS and still
drop TCP (connect timeout). Notaire's `.cursor/start.sh` switches the host to
`iptables-legacy` and restarts the daemon before compose. A daemon that was
started on nftables shows the timeout; after the legacy switch, TCP between
containers on a user-defined network succeeds and the local compose below is
the one to run. If the daemon cannot be restarted, use the cloud compose in
the next section instead.

Wiring:

- Prometheus scrapes `notary-backend:8080` `/actuator/prometheus` with `ACTUATOR_USER` and `ACTUATOR_PASSWORD` (Compose secrets, not a password written into `prometheus.yml`).
- The postgres exporter connects to `notary-postgres:5432` as `POSTGRES_EXPORTER_USER`.
- The API exports OTLP to `http://devsecops-otel-collector:4318` on the shared network. The collector does not publish that port on the host in this mode.
- Flyway runs on API startup with `SPRING_FLYWAY_BASELINE_ON_MIGRATE=true` (development only).
- Images in the compose file are `ghcr.io/matiaspakua/notaire/backend:0.12.0` and `frontend:0.12.0`. `start.sh` builds them when the registry copy is not local.

## Cloud compose

Nested Docker often cannot bridge containers. Notaire's
`docker-compose.cloud.yml` overrides the application file: `network_mode: host`,
JDBC at `127.0.0.1:5432`, frontend `BACKEND_URL` at `127.0.0.1:8080`.

```bash
export COMPOSE_FILE=docker-compose.yml:docker-compose.cloud.yml
export OTEL_METRICS_URL=http://127.0.0.1:4318/v1/metrics
export OTEL_TRACES_URL=http://127.0.0.1:4318/v1/traces
docker compose --env-file .env up -d postgres backend frontend
INFRA_CLOUD=1 bash infra/scripts/start-infra.sh
```

`INFRA_CLOUD=1` adds `infra/observability/docker-compose.cloud.yml`:

- The collector listens on `127.0.0.1:4318` and `127.0.0.1:4317`.
- Prometheus, the blackbox exporter and the postgres exporter map
  `notary-backend`, `notaire-frontend`, `notary-postgres` and `notary-pgadmin`
  to `host-gateway`, because those containers are not on the bridge.
- If `notaire_notary-network` does not exist, cloud mode creates it so the
  observability services can still attach to each other. The application
  containers do not join it.

The application cloud file does not itself rewrite the OTEL URLs. Export the
two variables above (or set them in `.env`) until that override lands.
Tracked as notaire #2544.

## Production compose

`docker-compose.prod.yml` in the Notaire repository. No pgAdmin. PostgreSQL,
the API and the frontend publish no host port. nginx (`notary-reverse-proxy`)
is the only ingress, on port 80, and it mounts
`infra/deploy/kustomize/base/nginx.conf`. `ENVIRONMENT=production`.
Flyway baseline-on-migrate is false. Secrets use `${VAR:?}` with no admin
default. This file is not the cloud override: it keeps bridge networking.

```bash
docker compose -f docker-compose.prod.yml --env-file .env up -d --build
```

## Kubernetes

Base: `deploy/kustomize/base` (postgres, backend, frontend, reverse-proxy).
Secrets are placeholders in `notaire-secrets`. Replace them at apply time.
CD publishes images; apply is manual.

| Overlay | Path | Label | Images |
|---------|------|-------|--------|
| Staging | `deploy/kustomize/overlays/staging` | `environment=staging` | `ghcr.io/matiaspakua/notaire/backend:0.12.0`, `frontend:0.12.0` |
| Production | `deploy/kustomize/overlays/prod` | `environment=production` | same tags |

Both overlays keep the base replica count of 1. Raise it only after a capacity
review; the k6 report records one host, not a cluster.

The four services run as users 999, 1000, 1001 and 101, on a read-only file
system, with the writable places named on the operation page.

A pod restart loses the database (#2489). This installation must not hold an office's data.

```bash
bash scripts/validate-manifests.sh
kustomize build deploy/kustomize/overlays/staging
kustomize build deploy/kustomize/overlays/prod
# Create the real Secret first. Render the overlay, drop the placeholder
# Secret, then kubectl apply -f of that render. Do not apply the overlay as a whole.
```

The API in both overlays sets `ENVIRONMENT=production` and
`SPRING_FLYWAY_BASELINE_ON_MIGRATE=false`, and reads `ACTUATOR_USER` /
`ACTUATOR_PASSWORD` from the Secret.

## What is not an environment

SonarQube, Grafana and Homer are part of the local observability compose.
They are not deployed by the Kustomize overlays.
