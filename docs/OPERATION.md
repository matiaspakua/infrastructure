# Operating the infrastructure

Commands are run from the repository root while `infra/` is co-located.
Prerequisites: [PREPARATION](PREPARATION.md); variables: [CONFIGURATION](CONFIGURATION.md).

## Start and stop

```bash
bash workspace/stack/start-all.sh               # application, then infra
bash infra/scripts/start-infra.sh       # infra only (application must be up)
docker compose -f infra/observability/docker-compose.yml --env-file infra/.env down   # stop
```

Open Homer at http://localhost:8888 for links to every service. Local Grafana
(`http://127.0.0.1:3001`) and SonarQube (`http://127.0.0.1:9000`) open without a
login (#1413); both ports are bound to loopback only. Recreate those containers
after pulling if an older volume still shows a login form.

## Incidents

When health, Postgres or Grafana panels fail, follow
[INCIDENT-RUNBOOK.md](INCIDENT-RUNBOOK.md). Each Prometheus alert has its own
checks in [ALERT-RUNBOOKS.md](ALERT-RUNBOOKS.md). Objectives are in
[SLO.md](SLO.md). Environments and the secret matrix are in
[ENVIRONMENTS.md](ENVIRONMENTS.md) and
[CONFIG-SECRET-MATRIX.md](CONFIG-SECRET-MATRIX.md). The incident page is the
response for #288. It does not set an on-call rota.

## Health check

```bash
bash infra/scripts/check-infra.sh
```

Checks Homer, SonarQube, Prometheus, Grafana, Loki, Promtail, the exporter and
the application endpoints. Quick manual probes:

```bash
curl http://localhost:8080/actuator/health
curl http://localhost:9090/api/v1/targets        # all targets UP
curl http://localhost:3001/api/health
curl http://localhost:3100/ready
curl http://localhost:9187/metrics | head
```

## Prove Grafana panels hold data (#1735)

After the stack is up and traffic has run (Bruno, Playwright, or
`verify-signals.sh --with-e2e`), assert that key provisioned dashboards are
present in Grafana and that their panel PromQL returns series (same queries the
UI renders):

```bash
python3 infra/scripts/verify_grafana_panels.py
# or after signal checks:
bash infra/scripts/verify-signals.sh --with-grafana-panels
# traffic + signals + panels:
bash infra/scripts/verify-signals.sh --with-e2e --with-grafana-panels
```

Covers `notaire-status`, `notaire-postgres`, `notaire-backend`, and
`notaire-quality`. Uses `GRAFANA_ADMIN_*` / Prometheus at `localhost:3001` /
`9090` (override with `GRAFANA_URL` / `PROMETHEUS_URL`). Inventory lives in
`infra/scripts/grafana_panel_inventory.py` (guarded by
`infra/tests/test_grafana_panel_proof.py`).

## Dashboards and logs

- Start here: stack overview http://localhost:3001/d/notaire-stack-status, Notaire only
  http://localhost:3001/d/notaire-status. Both link to the specialist dashboards below.
  Triage: a red service tile or firing alert points to the matching specialist view
  (API/JVM: backend, DB: PostgreSQL, logins: auth, error evidence: logs).
  Status tiles come from blackbox probes (reachability, not a business transaction);
  a probe that is `0` for 2 minutes fires `ServiceDown`.
- Alerts: http://localhost:9093 (Alertmanager) lists firing alerts grouped by alert and service; silence one there
  with `amtool` or the UI. Prometheus' own view is http://localhost:9090/alerts.
- Drill-down: http://localhost:3001/d/notaire-infra-resources (host), `/d/notaire-frontend`,
  `/d/notaire-observability-health` (are the monitoring tools themselves healthy?), `/d/notaire-traces`.
- Backend: http://localhost:3001/d/notaire-backend (includes **Product version** from Micrometer `version=${app.version}`)
- PostgreSQL: http://localhost:3001/d/notaire-postgres — business counts need the exporter
  extend-query path (`PG_EXPORTER_EXTEND_QUERY_PATH`); recreate `postgres-exporter` after pull.
- Quality / SonarQube: http://localhost:3001/d/notaire-quality (probes + markdown load guide)
- Auth and security: http://localhost:3001/d/notaire-auth
- Logs: Grafana → Explore → Loki, for example
  `{container_name="notary-backend"} | json` or `{service="notaire"}`
  (labels: `container`, `container_name`, `service`, `app`, `level`).
  JSON lines also carry `serviceVersion` (same packaged SEMVER).

### Loading provisioned dashboards

Dashboards are Git-managed under
`infra/observability/grafana/provisioning/dashboards/` and loaded automatically when
Grafana starts (`dashboard.yml` provider). There is no manual import step. After
changing JSON on disk, recreate Grafana:

```bash
docker compose -f infra/observability/docker-compose.yml --env-file infra/.env up -d --force-recreate grafana
```

Guards: `python3 infra/tests/test_obs_dashboard_wiring.py` (and `bash infra/verify.sh`).

## Code quality (SonarQube)

```bash
bash infra/scripts/run-sonar.sh
```

Waits for SonarQube, handles the first-login password change, generates an
analysis token (saved as `SONAR_TOKEN` in your env file), applies the "Notaire way"
quality gate and a 30-day new-code period to both projects, then analyzes:

- `notaire-backend`: backend tests + JaCoCo, Maven scanner (settings in `backend-api/pom.xml`).
- `notaire-frontend`: Vitest `lcov` coverage + ESLint JSON report, scanner container
  (`frontend/sonar-project.properties`; needs Docker and the running infra stack).

Each analysis waits for its quality gate and the script exits non-zero if one fails.
Results: http://localhost:9000/dashboard?id=notaire-backend and `?id=notaire-frontend`.

Community features in use: quality gates on new code, quality profiles ("Sonar way"),
security hotspots, coverage and test-result import, external ESLint issues, duplication
and maintainability/reliability/security ratings, new-code period. Not used (paid
editions): pull-request decoration and, depending on your Community Build version,
branch analysis.

## Verify that the infra does its job

```bash
bash infra/scripts/verify-signals.sh              # check what the stack has recorded so far
bash infra/scripts/verify-signals.sh --with-e2e   # run the Playwright suite first to generate traffic
```

Prints PASS / FAIL / SKIP for: Prometheus targets up, Alertmanager wired, backend metrics by scrape and
through the OTLP collector, frontend metrics, Loki backend and frontend request logs, trace ids on log
lines, Tempo traces, and the SonarQube projects. It exits non-zero on any FAIL. "Data present" means data
from the last 30 minutes, so a FAIL on logs after a quiet period means "no traffic", not "broken": generate
requests (or use `--with-e2e`) and run it again. SonarQube is SKIP until `run-sonar.sh` has created the
projects and credentials are in the env file.

## Reports

```bash
bash scripts/generate-report.sh    # Markdown + HTML under reports/ (git-ignored)
```

A dated validation report that is kept is written under `docs/reports/` after
the commands in that report have been run. It copies measured numbers only.

## Manifest validation

A pod restart loses the database (#2489). This installation must not hold an office's data.

```bash
bash scripts/validate-manifests.sh
```

Runs `kustomize build` and kubeconform for `overlays/staging` and `overlays/prod`.

## Resilience

With the application containers up:

```bash
bash scripts/resilience-check.sh
```

The script copies `notaire` into the test database `notaire_restore_check` by
piping `pg_dump` into `pg_restore`. It does not write a dump file. It compares
`flyway_schema_history`, removes the test database, then restarts
`notary-backend` and `notary-postgres` and waits for health. It prints the
dump size and the two recovery times. After every ending, including a failure
or an interruption, nothing remains: no dump file and no test database.

Only one check runs at a time. A second one stops and leaves the first alone.
A check that was killed by force can leave `notaire_restore_check` until the
next check or until you remove it. Use one infrastructure version per machine.

To find a leftover:

```bash
docker ps -a --filter name=resilience-copy
docker exec notary-postgres psql -U admin -d postgres -c "SELECT datname FROM pg_database;"
docker exec notary-postgres stat /var/lib/postgresql/data/notaire-backup.dump
docker exec notary-postgres sh -c 'cd /tmp && ls -1'
```

To remove a leftover:

```bash
docker rm -f notary-postgres-resilience-copy
docker exec notary-postgres psql -U admin -d postgres -c "DROP DATABASE IF EXISTS \"notaire_restore_check\" WITH (FORCE);"
docker exec notary-postgres rm -f /var/lib/postgresql/data/notaire-backup.dump
docker exec notary-postgres sh -c 'cd /tmp && rm -f notaire-backup.dump'
```

`RESTORE_DB` may still name another real database on the same server. That
database would be dropped. Do not point it at the application's database.

## Load test

```bash
# CU74 load profile (default): 10 virtual users, p95 < 2s, errors < 1%
k6 run -e BASE_URL=http://localhost:8080 -e ADMIN_USER=admin -e ADMIN_PASSWORD=admin \
  -e K6_PROFILE=load performance/k6/load-test.js

# Short single-user pass, same thresholds
k6 run -e BASE_URL=http://localhost:8080 -e ADMIN_USER=admin -e ADMIN_PASSWORD=admin \
  -e K6_PROFILE=smoke performance/k6/load-test.js
```

## Staging deployment (Kustomize)

A pod restart loses the database (#2489). This installation must not hold an office's data.

Needs `kustomize` v5+ and a Kubernetes cluster (not provided here).

1. Pin the GHCR SHA tags published by CD (replace `sha-PLACEHOLDER`):

   ```bash
   cd infra/deploy/kustomize/overlays/staging
   kustomize edit set image \
     notaire-backend=ghcr.io/<owner>/notaire/backend:<git-sha> \
     notaire-frontend=ghcr.io/<owner>/notaire/frontend:<git-sha>
   ```

2. Create the real Secret (never commit values):

   ```bash
   kubectl -n notaire create secret generic notaire-secrets \
     --from-literal=POSTGRES_DB=... --from-literal=POSTGRES_USER=... \
     --from-literal=POSTGRES_PASSWORD=... \
     --from-literal=SPRING_DATASOURCE_URL=jdbc:postgresql://postgres:5432/... \
     --from-literal=JWT_SECRET=... \
     --from-literal=ACTUATOR_USER=... --from-literal=ACTUATOR_PASSWORD=... \
     --from-literal=APP_ADMIN_USER=... --from-literal=APP_ADMIN_PASSWORD=... \
     --from-literal=POSTGRES_EXPORTER_USER=... --from-literal=POSTGRES_EXPORTER_PASSWORD=... \
     --from-literal=NOTAIRE_MFA_ENCRYPTION_KEY="$(openssl rand -base64 32)" \
     --dry-run=client -o yaml | kubectl apply -f -
   ```

3. Render, validate and apply. Leave the placeholder Secret out of the apply,
   so the real Secret is not overwritten:

```bash
bash scripts/validate-manifests.sh
kustomize build deploy/kustomize/overlays/staging > rendered-staging.yaml
python3 -c 'import yaml,sys; docs=[d for d in yaml.safe_load_all(open("rendered-staging.yaml")) if d]; kept=[d for d in docs if not (d.get("kind")=="Secret" and (d.get("metadata") or {}).get("name")=="notaire-secrets")]; yaml.safe_dump_all(kept, open("rendered-staging-no-secret.yaml","w"), sort_keys=False)'
kubectl apply -f rendered-staging-no-secret.yaml
kustomize build deploy/kustomize/overlays/prod > rendered-prod.yaml
python3 -c 'import yaml,sys; docs=[d for d in yaml.safe_load_all(open("rendered-prod.yaml")) if d]; kept=[d for d in docs if not (d.get("kind")=="Secret" and (d.get("metadata") or {}).get("name")=="notaire-secrets")]; yaml.safe_dump_all(kept, open("rendered-prod-no-secret.yaml","w"), sort_keys=False)'
kubectl apply -f rendered-prod-no-secret.yaml
python3 tests/test_staging_kustomize.py
```

The four services run as a user that is not root, on a read-only file system,
with no privilege escalation, no capabilities and the default system call
filter:

| Service | User | Writable places |
|---------|------|-----------------|
| postgres | 999 | `/var/lib/postgresql/data`, `/var/run/postgresql` |
| backend | 1000 | `/tmp` |
| frontend | 1001 | none |
| reverse-proxy | 101 | `/tmp` |

Show that the restrictions are active:

```bash
kubectl -n notaire get deploy postgres backend frontend reverse-proxy -o yaml | grep -A20 securityContext
kubectl -n notaire exec deploy/backend -- cat /proc/1/status
```

## Update

The Kubernetes database sits on temporary storage. An update of a running
installation **erases** that database unless a verified copy exists first.

1. Copy the database and verify the copy before anything is applied:

```bash
kubectl -n notaire exec deploy/postgres -- sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > notaire-before-update.sql
test -s notaire-before-update.sql
```

2. Only after that verified copy, apply the new release as in the staging
   steps above (`kubectl apply` of the rendered overlay without the placeholder
   Secret).

## Undo

Undo on temporary storage **erases** the data unless a verified copy exists
first. Copy the database as in the update steps above before anything is
applied.

Ask which data folder the hardened database used, while it is still running.
The question takes the user and the database name from the running database:

```bash
kubectl -n notaire exec deploy/postgres -- sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "show data_directory"'
```

Then scale the services to 0 and wait until no pod remains. Going back also
brings back the rolling update, so two database pods must not open one volume.

```bash
kubectl -n notaire scale deploy/postgres deploy/backend deploy/frontend deploy/reverse-proxy --replicas=0
kubectl -n notaire wait --for=delete pod --all --timeout=180s
```

Apply the previous overlay without the placeholder Secret, and without starting
the database. The previous release is `infra-v1.1.2`. Obtain its manifests from
the infrastructure repository, then render the staging overlay. From the
co-located root that repository is the `infra` submodule. From a standalone
infrastructure clone it is this repository. The previous release has
`replicas: 1` and no `PGDATA`, so the rendered postgres Deployment must keep
`replicas: 0` until the nested folder is set:

From the co-located root:

```bash
mkdir -p previous-release
git --git-dir="$(git rev-parse --git-path modules/infra)" archive infra-v1.1.2 deploy/kustomize | tar -x -C previous-release
```

From a standalone infrastructure clone:

```bash
mkdir -p previous-release
git archive infra-v1.1.2 deploy/kustomize | tar -x -C previous-release
```

Then render the staging overlay and apply it:

```bash
kustomize build previous-release/deploy/kustomize/overlays/staging > rendered-undo.yaml
python3 -c 'import yaml,sys; docs=[d for d in yaml.safe_load_all(open("rendered-undo.yaml")) if d]; kept=[d for d in docs if not (d.get("kind")=="Secret" and (d.get("metadata") or {}).get("name")=="notaire-secrets")]; yaml.safe_dump_all(kept, open("rendered-undo-no-secret.yaml","w"), sort_keys=False)'
python3 -c 'import yaml,sys; docs=[d for d in yaml.safe_load_all(open("rendered-undo-no-secret.yaml")) if d];
for d in docs:
    if d.get("kind")=="Deployment" and (d.get("metadata") or {}).get("name")=="postgres":
        d.setdefault("spec", {})["replicas"] = 0
yaml.safe_dump_all(docs, open("rendered-undo-stopped.yaml","w"), sort_keys=False)'
kubectl -n notaire get deploy/postgres -o yaml > running-postgres.yaml
python3 -c 'import yaml
running=yaml.safe_load(open("running-postgres.yaml"))
data=next(v for v in running["spec"]["template"]["spec"]["volumes"] if v.get("name")=="postgres-data")
docs=[d for d in yaml.safe_load_all(open("rendered-undo-stopped.yaml")) if d]
for d in docs:
    if d.get("kind")=="Deployment" and (d.get("metadata") or {}).get("name")=="postgres":
        vols=d["spec"]["template"]["spec"]["volumes"]
        d["spec"]["template"]["spec"]["volumes"]=[data if v.get("name")=="postgres-data" else v for v in vols]
yaml.safe_dump_all(docs, open("rendered-undo-stopped.yaml","w"), sort_keys=False)'
kubectl apply -f rendered-undo-stopped.yaml
```

If the folder answer was `/var/lib/postgresql/data/pgdata`, point the previous
release at that nested folder while the database is still stopped:

```bash
kubectl -n notaire set env deploy/postgres PGDATA=/var/lib/postgresql/data/pgdata
```

Then start the previous database:

```bash
kubectl -n notaire scale deploy/postgres --replicas=1
```

4. Reach the app only through the reverse-proxy LoadBalancer. A published image
   does **not** mean the cluster was updated: apply is a separate manual step.

## Troubleshooting

**Prometheus cannot scrape the backend** — on a development installation, check
`curl http://localhost:8080/actuator/health` and
`curl -u $ACTUATOR_USER:$ACTUATOR_PASSWORD http://localhost:8080/actuator/prometheus`.
On production, follow the BackendDown alert: health goes through port 80.
The targets page is http://localhost:9090/targets. Confirm the container shares
the application network.

**Loki receives no logs** — `curl http://localhost:3100/ready`,
`docker logs devsecops-promtail`, and check the Promtail mounts.

**Grafana dashboards missing** — check http://localhost:3001/datasources,
`docker logs devsecops-grafana`, and that the JSON in
`observability/grafana/provisioning/dashboards/` is valid.

**Exporter has no metrics** — `curl http://localhost:9187/metrics`, verify the
exporter credentials against Flyway V12, and the queries in
`observability/prometheus/postgres_exporter.yml`.

**"Application network not found"** — start the application first. An office
uses `docker compose -f docker-compose.prod.yml --env-file .env up -d --build`.
Development uses `bash workspace/stack/start.sh`.

### Constrained hosts and cloud sandboxes

**SonarQube web stops with `no_shard_available_action_exception`** — Elasticsearch treats a host that
reports little usable disk as over its flood watermark. Set
`SONAR_SEARCH_JAVAADDITIONALOPTS=-Dcluster.routing.allocation.disk.threshold_enabled=false`. Also run
`sysctl -w vm.max_map_count=262144`, and override `ulimits.nofile` below 65536 when the host hard limit is lower.

**Backend Sonar analysis fails with `InvalidPathException ... CU01 ??? Preparar Presupuesto.md`** — the JVM
runs in the POSIX locale and cannot decode the file name. Export `LC_ALL=C.UTF-8` and pass
`-Dsun.jnu.encoding=UTF-8`.

**`docker build` cannot reach package mirrors** — run the built jar or `.next/standalone` in
`eclipse-temurin:26-jre-alpine` or `node:22-alpine` on the Compose network, with the aliases
`notary-backend`, `notaire-frontend` and `postgres`.

**Next Maven package fails after `docker run -v <file>:...`** — a missing host file is created as a
directory of that name. Remove it before packaging.

**Docker Hub answers 429 on image pulls** — retry after a short wait.

## Rollback

Observability: `docker compose ... down`, redeploy the previous revision of `infra/`
and start again; volumes persist. Staging: follow **Undo** above.
