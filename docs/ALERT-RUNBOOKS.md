# Alert runbooks

One section per Prometheus alert in `observability/prometheus/alert-rules.yml`
and `observability/prometheus/alert-rules-stack.yml`. Objectives are in
[SLO](SLO.md). There is no on-call rota. Escalation is the note in
[INCIDENT-RUNBOOK](INCIDENT-RUNBOOK.md): tell the repository owner what failed,
which command showed it, and the time.

These steps were not executed as a drill in this document. A validation report
records whatever a particular host actually saw.

## HighLoginFailureRate

**Severity:** warning.

**Meaning:** More than half of `notaire_operation_total` login samples failed
for 2 minutes.

**Check:** Open Grafana `notaire-auth`. Query Prometheus for
`notaire_operation_total{operation="login"}` by `status`.

**Mitigate:** Confirm the clients are using the seeded admin from `.env`. A
test suite with a wrong password produces the same alert. If the passwords are
correct, read `docker logs notary-backend --tail 200` for the login handler.

## SuspiciousLoginActivity

**Severity:** critical.

**Meaning:** Bad-credential logins exceed 0.5 per second for 1 minute.

**Check:** Same dashboard as HighLoginFailureRate. Compare the source addresses
in Loki: `{container_name="notary-backend"} | json | status="bad_credentials"`.

**Mitigate:** This repository's Alertmanager has no external receiver. Stopping
the client that is guessing passwords is the mitigation. Do not change
`JWT_SECRET` as a first step; that logs every session out and does not stop
the guesses.

## LoginLockoutSpike

**Severity:** warning.

**Meaning:** At least one login outcome is `locked`.

**Check:** `notaire-auth` and the user row in PostgreSQL (the account lock
columns the API writes). `docker exec notary-postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"`
then inspect the user table the API uses. Do not unlock an account whose
password is still being guessed.

## BackendDown

**Severity:** critical.

**Meaning:** `up{job="notaire-backend"}` has been 0 for 1 minute. Prometheus
cannot scrape the API.

**Check:** `curl -u "$ACTUATOR_USER:$ACTUATOR_PASSWORD" http://localhost:8080/actuator/prometheus`
and `curl http://localhost:8080/actuator/health`. Then
`docker logs notary-backend --tail 200`.

**Mitigate:** `docker restart notary-backend` and wait until the health curl
returns `"status":"UP"`. If the scrape is 401, the API and Prometheus disagree
on `ACTUATOR_PASSWORD`: recreate the API so it reloads `.env`, then recreate
Prometheus so it reloads the secret files.

## ServiceDown

**Severity:** critical.

**Meaning:** A blackbox `probe_success` series has been 0 for 2 minutes. The
`service` label names the probe (frontend, backend, postgres, pgadmin, or a
monitoring service).

**Check:** Prometheus targets, then the URL in
`observability/prometheus/prometheus.yml` for that probe. A 0 on `backend`
with BackendDown also firing is one outage, not two.

**Mitigate:** Restart the container whose name matches the probe
(`notary-backend`, `notaire-frontend`, `notary-postgres`, `notary-pgadmin`,
or the `devsecops-*` name). Re-run `bash scripts/check-infra.sh`.

## HighJvmHeapUsage

**Severity:** warning.

**Meaning:** Heap used / heap max on `notaire-backend` is above 85% for 5
minutes.

**Check:** Grafana `notaire-backend`. `docker stats notary-backend --no-stream`.

**Mitigate:** The local compose limit is 1024m and the Deployment limit is
1024Mi. A short spike during startup or a load test can cross 85% and clear.
If it stays high with no traffic, capture a thread dump from
`/actuator/threaddump` (actuator credentials) and restart the API. Raising the
limit is a capacity change, not the first restart.

## TargetDown

**Severity:** critical.

**Meaning:** Any Prometheus target has `up == 0` for 2 minutes. The `job` and
`instance` labels say which one.

**Check:** `http://localhost:9090/targets`.

**Mitigate:** Restart that container. A target that is down because the
application network is missing is fixed by starting the application first
(`bash workspace/stack/start.sh`), then `bash scripts/start-infra.sh`.

## HighHttp5xxRatio

**Severity:** critical.

**Meaning:** More than 5% of `http_server_requests` on the API are status 5xx
for 5 minutes. This is the page threshold. The k6 budget is stricter (under
1% failed).

**Check:** Grafana `notaire-backend` and
`{container_name="notary-backend"} | json | level="ERROR"` in Loki.

**Mitigate:** Read the exception in the log before restarting. A 5xx storm
during Flyway failure is a database problem: follow the Postgres section of
the incident runbook.

## HighApiLatency

**Severity:** warning.

**Meaning:** API p95 is above 2 seconds for 10 minutes. Same 2 second line as
the k6 threshold `p(95)<2000` (CU74).

**Check:** Grafana `notaire-backend` and `notaire-postgres`. A saturated pool
will show ConnectionPoolSaturated or HighDatabaseConnections at the same time.

**Mitigate:** If a load test is running, the alert is the test crossing CU74.
If it fires with no test, restart only after the log shows a stuck request.
Do not raise the threshold to clear the page.

## HighDatabaseConnections

**Severity:** warning.

**Meaning:** `pg_stat_database_numbackends` for database `notaire` is above
80% of `max_connections` for 5 minutes.

**Check:** `docker exec notary-postgres psql -U "$POSTGRES_USER" -d notaire -c "SELECT count(*) FROM pg_stat_activity;"`
and the postgres dashboard.

**Mitigate:** Stop the extra clients (a second exporter, a GUI, a restore)
before raising `max_connections`. Confirm the exporter is using
`POSTGRES_EXPORTER_USER`, not the application user, so the two pools stay
separate.

## ConnectionPoolSaturated

**Severity:** warning.

**Meaning:** An Hikari pool on the API is above 90% of its max for 5 minutes.

**Check:** Grafana `notaire-backend`, pool label on the series.

**Mitigate:** HighApiLatency often follows. Look for a transaction that does
not return the connection (a slow query in the postgres dashboard) before
changing the pool size.

## HostMemoryLow

**Severity:** warning.

**Meaning:** `node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes` is
under 10% for 10 minutes. This is the Docker host, via node-exporter.

**Check:** `docker stats --no-stream`. SonarQube is the usual large process.

**Mitigate:** Stop SonarQube when this host is only running the application
and the metrics path. Do not silence the alert and keep allocating.

## HostDiskLow

**Severity:** warning.

**Meaning:** A filesystem larger than 1 GB, of type ext4, xfs or btrfs, has
under 10% free for 10 minutes.

**Check:** `df -h` on the host. The alert labels carry `mountpoint` and
`device`.

**Mitigate:** `docker system df` and remove unused images and volumes that
are not `postgres_data`. Do not delete `postgres_data` to clear the page.
A backup dump belongs in `/tmp` or another volume, not in the database volume.
