# Incident runbook

Use this when the notarial stack is up in the wrong way: health fails, Postgres
is unreachable, or Grafana panels are empty. Day-to-day start and stop stay in
[OPERATION.md](OPERATION.md). Per-alert checks are in
[ALERT-RUNBOOKS.md](ALERT-RUNBOOKS.md). This page does not define an on-call rota. No
on-call rota is configured. The repository owner is the escalation until one
exists. A practice exercise has not been recorded here.

Run every command in the folder of the installation. Compose takes the project,
and so the volume, from that folder name. The same command in another folder
starts an empty database.

Development keeps one line: use `bash workspace/stack/start.sh`, never on an office's
installation.

## Scenarios

### Application health is not OK

The first health check is expected to fail while the backend is down. Go on.

1. `curl -fsS http://localhost/actuator/health`
2. `docker compose -f docker-compose.prod.yml --env-file .env ps -a`
3. `docker logs notary-backend --tail 200`
4. `docker compose -f docker-compose.prod.yml --env-file .env restart backend`
   Skip this restart only if the listing above shows no backend.
5. `docker compose -f docker-compose.prod.yml --env-file .env up -d --wait --wait-timeout 180 backend`
6. `docker compose -f docker-compose.prod.yml --env-file .env restart reverse-proxy`
7. `docker compose -f docker-compose.prod.yml --env-file .env up -d --wait --wait-timeout 180`
8. `curl -fsS --max-time 10 --retry 12 --retry-delay 5 --retry-connrefused http://localhost/actuator/health`

A step that reaches its limit has failed: read the log again and escalate.

### Postgres is not accepting connections

Never delete the data volume. Backups are tracked in #256; this runbook does not restore a dump.

1. `docker ps -a --filter name=notary-postgres`
2. `docker logs notary-postgres --tail 200`
3. `docker compose -f docker-compose.prod.yml --env-file .env up -d --wait --wait-timeout 120 postgres`
4. `docker compose -f docker-compose.prod.yml --env-file .env exec -T postgres sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'`
5. `docker compose -f docker-compose.prod.yml --env-file .env up -d --wait --wait-timeout 180`
6. `curl -fsS --max-time 10 --retry 12 --retry-delay 5 --retry-connrefused http://localhost/actuator/health`

### Grafana panels are empty

1. Confirm infra is up: `bash infra/scripts/check-infra.sh`
2. `bash infra/scripts/verify-signals.sh --with-grafana-panels`
3. A failing panel name in that output is the next place to look. Do not treat a green script as a claim that every dashboard in the UI was opened by hand.

The application section of `check-infra.sh` is for development. Production health is the curl through port 80.

## Escalation

No on-call rota is configured. Tell the repository owner what failed, which
command showed it, and the time. Do not page a vendor from this document.

## Communication

Copy this note. Fill the blanks. Do not add a cause you have not seen.

```text
Incident: <one line>
Seen at: <time>
Command: <the command and its result>
Impact: <who cannot work>
Next check: <the recovery command you will run>
```

## Post-incident

After the service is back, write a short note:

- What the operator saw
- Which command showed the failure
- What was restarted or left alone
- What is still open (including #256 if data recovery was in question)

Do not describe a practice exercise as finished unless the owner records one
elsewhere.

## Recovery checklist

- [ ] `curl -fsS http://localhost/actuator/health` returns 200
- [ ] `docker compose -f docker-compose.prod.yml --env-file .env ps` shows the four services running
- [ ] If panels were the symptom, `bash infra/scripts/verify-signals.sh --with-grafana-panels` exits 0
- [ ] The owner has the communication note
