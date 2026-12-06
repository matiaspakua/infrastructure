# Infra validation report — 2026-12-06

Host commands run against Notaire `main` at `3ab028c489cd28a968fe1f2624598265c2f87970`
with this infrastructure tree bind-mounted at `infra/`. Every figure below is
copied from a command output on this host. Nothing in this file is a target
or an estimate.

## Tool versions

| Tool | Reported version |
|------|------------------|
| k6 | v1.6.1 (commit/2ac2bb560e, go1.25.7, linux/amd64) |
| kustomize | v5.8.3 |
| kubeconform | v0.8.0 |
| Docker client / server | 29.1.3 |
| Docker Compose | 2.40.3 |

## Static checks

`bash verify.sh` from the infrastructure checkout (no adopter compose files):
exit 0. Sum of every `Ran N tests` line: **149**. Sum of every `skipped=`
marker: **41**.

`bash verify.sh` from `/home/ubuntu/notaire/infra` (adopter checkout): exit 0.
Sum of every `Ran N tests` line: **149**. Sum of every `skipped=` marker: **0**.

`bash scripts/validate-manifests.sh` (Kubernetes 1.32.0):

| Overlay | Resources | kubeconform summary |
|---------|-----------|---------------------|
| staging | 11 | Valid: 11, Invalid: 0, Errors: 0, Skipped: 0 |
| prod | 11 | Valid: 11, Invalid: 0, Errors: 0, Skipped: 0 |

`docker compose -f observability/docker-compose.yml -f observability/docker-compose.cloud.yml --env-file` the Notaire `.env` `config`: exit 0. The live stack below used the local bridge compose, not this cloud file.

## Bring-up

`docker pull ghcr.io/matiaspakua/notaire/backend:0.12.0` returned `not found`.
The API and the frontend images were built locally by `docker compose` (`backend Built`, `frontend Built`).

Before `iptables` was switched to legacy, the API log showed Flyway
`Connect timed out` to PostgreSQL and `workspace/stack/start.sh --skip-build`
exited 1. After `iptables-legacy` and a daemon restart, a user-defined bridge
accepted a TCP connection (`TCP_OK` from `nc -z`). The same `start.sh --skip-build`
still printed `dependency failed to start: container notary-backend is unhealthy`
and `EXIT:1`. A later `docker ps` showed `notary-backend` healthy.
`docker compose up -d frontend` then reported `notaire-frontend` healthy.
`curl` of `/actuator/health` returned `{"groups":["liveness","readiness"],"status":"UP"}`.

Flyway, `SELECT version, description, success FROM flyway_schema_history ORDER BY installed_rank`: **55 rows, every `success` value `t`**, versions 1 through 55. A later `SELECT count(*) FROM flyway_schema_history WHERE success` also returned **55**.

## Health, scrapes, signals, dashboards

`bash infra/scripts/check-infra.sh` at Sun Dec 6 01:36:20 PM UTC 2026:
Total Checks 16, Passed 16, Failed 0.

Prometheus `api/v1/targets` after that check: **25 targets, 25 up, 0 not up**.
Jobs up: alertmanager-metrics, cadvisor, frontend-metrics, grafana, loki,
node-exporter, notaire-backend, notaire-postgres, otel-collector,
otel-collector-self, probe-backend, probe-frontend, probe-grafana, probe-homer,
probe-loki, probe-pgadmin, probe-postgres, probe-prometheus, probe-promtail,
probe-security-reports, probe-sonar-db, probe-sonarqube, prometheus,
promtail-metrics, tempo-metrics.

`bash infra/scripts/verify-signals.sh` before any request through the Next.js
proxy: 8 passed, 1 failed, 2 skipped. The failure was `loki frontend request logs`
(`no frontend proxy logs in the last 30 minutes`). k6 had called the API on
port 8080 directly.

After `POST /api/v1/users/login` through `http://127.0.0.1:3000` (HTTP 200)
and `GET /api/v1/people` (HTTP 200), the same script with
`--with-grafana-panels`:

| Check | Result |
|-------|--------|
| signals | 9 passed, 0 failed, 2 skipped |
| Grafana panels | 13 passed, 0 failed, 0 skipped |

Signal lines that passed included Actuator scrape (`1 found`), OTLP via the
collector (`8 found`), frontend metrics (`1 found`), Loki backend request logs
(`1 found`), Loki frontend proxy logs (`1 found`), log lines with a trace id
(`1 found`), Tempo (`5 found`), Alertmanager (`1 alertmanager(s) active`).
The two skips are the SonarQube projects `notaire-backend` and
`notaire-frontend`: `not authenticated (set SONAR_ADMIN_USER / SONAR_ADMIN_PASSWORD)`.
SonarQube's own system-status check in `check-infra.sh` was HTTP 200.
`run-sonar.sh` was not run, so those projects were not created.

Panel lines included `notaire-status/Backend probe` 1 series,
`notaire-status/Product version` 1 series, `notaire-postgres/Active connections`
1 series, `notaire-postgres/Connections by state` 2 series,
`notaire-postgres/Cache hit ratio` 1 series, `notaire-backend/HTTP request rate`
10 series, `notaire-backend/JVM heap` 6 series.

`api/v1/alerts` at the same point: alerts_total 0, firing 0.

Instant Prometheus queries at that point:

| Query | Result |
|-------|--------|
| `histogram_quantile(0.95, sum(rate(http_server_requests_seconds_bucket{application="notaire-backend"}[5m])) by (le))` | 0.015279046139660817 |
| `sum(rate(http_server_requests_seconds_count{application="notaire-backend"}[5m]))` | 9.941617558292283 |
| 5xx ratio over 5 minutes | no series |
| `pg_stat_database_numbackends{datname="notaire"}` | 7 |
| `up{job="notaire-backend"}` | 1 |

JVM heap series for `job="notaire-backend"` (bytes, as returned):

| Pool | used | max |
|------|------|-----|
| G1 Eden Space | 58720256 | -1 |
| G1 Old Gen | 81596848 | 754974720 |
| G1 Survivor Space | 11112888 | -1 |

The same three pools were also returned with `job="otel-collector"` and the same numbers. No percentage was computed from a max of -1.

## k6

`k6` v1.6.1, `BASE_URL=http://127.0.0.1:8080`, profiles in
`performance/k6/load-test.js`. Both processes exited 0. Thresholds
`p(95)<2000` and `rate<0.01` are `ok: true` in `summary.json`.

| | smoke | load |
|--|-------|------|
| iterations | 57 | 901 |
| iteration rate | 0.9399362170634892 | 7.436153121478136 |
| http_reqs | 172 | 2704 |
| http_req_failed rate | 0 | 0 |
| checks passes / fails | 172 / 0 | 2704 / 0 |
| http_req_duration avg ms | 20.737737523255806 | 7.057245388683446 |
| med ms | 16.834691499999998 | 6.3946805 |
| p90 ms | 24.4349585 | 9.782277200000001 |
| p95 ms | 28.113886199999992 | 11.3294094 |
| min ms | 9.53498 | 3.413499 |
| max ms | 450.554807 | 261.862124 |

## Resilience

`bash infra/scripts/resilience-check.sh` exit 0:

```text
resilience_result=PASS
dump_bytes=115221
flyway_success_source=55
flyway_success_restored=55
backend_restart_recovery_seconds=10
postgres_restart_recovery_seconds=1
```

`pg_restore` ran into `notaire_restore_check`, which was then dropped.
`DROP DATABASE IF EXISTS notaire_restore_check` printed
`NOTICE:  database "notaire_restore_check" does not exist, skipping`
before the create. The application database was not dropped.

`check-infra.sh` after that script: Total Checks 16, Passed 16, Failed 0.

## Container sample

`docker stats --no-stream` after the signal check and before the resilience
restarts. CPU is this idle-after-load sample, not a peak during k6.

| Container | CPU | Memory |
|-----------|-----|--------|
| devsecops-sonarqube | 0.84% | 2.092GiB / 15.63GiB |
| notary-backend | 0.11% | 674.1MiB / 1GiB |
| notary-pgadmin | 0.03% | 221.3MiB / 15.63GiB |
| devsecops-sonar-db | 0.02% | 123.7MiB / 15.63GiB |
| devsecops-loki | 0.63% | 119.1MiB / 15.63GiB |
| devsecops-grafana | 0.16% | 117MiB / 15.63GiB |
| devsecops-otel-collector | 0.09% | 73.88MiB / 15.63GiB |
| devsecops-prometheus | 0.14% | 72.35MiB / 15.63GiB |
| notaire-frontend | 0.19% | 62.5MiB / 15.63GiB |
| devsecops-tempo | 0.27% | 52.3MiB / 15.63GiB |
| devsecops-cadvisor | 0.69% | 47.4MiB / 15.63GiB |
| notary-postgres | 3.88% | 41.2MiB / 15.63GiB |
| devsecops-promtail | 0.66% | 39.91MiB / 15.63GiB |
| devsecops-alertmanager | 0.06% | 16.2MiB / 15.63GiB |
| devsecops-blackbox-exporter | 0.01% | 14.37MiB / 15.63GiB |
| devsecops-node-exporter | 0.00% | 9.574MiB / 15.63GiB |
| devsecops-postgres-exporter | 0.00% | 9.098MiB / 15.63GiB |
| devsecops-security-reports | 0.00% | 4.559MiB / 15.63GiB |
| devsecops-dashboard | 0.00% | 1.145MiB / 15.63GiB |

CU74 says the system keeps RAM under 300 MB per process. The API container
in this sample is 674.1MiB. That comparison is filed on notaire as #2549.
The `start.sh` exit 1 is filed as notaire #2550. The cloud compose file
still leaves OTEL on the bridge hostname; that is notaire #2544.

Load-test reading of the same host is in
[2026-12-06-capacity-baseline.md](2026-12-06-capacity-baseline.md).
