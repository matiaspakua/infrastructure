# The recovery documents work on a production installation and keep the office's data

Issue: #2612 (factory intent NOTA-2). Use case: CU77, Operations Monitoring and Incident Management.
Main record, for the start script, the gates and Notaire's own documents:
`notaire/docs/openspec/changes/start-keeps-office-data.md`.

## Why

The incident runbook and two alert runbooks send the operator of a production installation to `workspace/stack/start.sh`, the
development script, which until #2612 erased the database. They also use port 8080, which production does not publish. HostDiskLow
tells the operator to remove volumes. The Kubernetes pages do not say, before the deploy command, that a pod restart loses the database.

## What changes

- **Incident runbook.** The application and Postgres scenarios and the checklist work on `docker-compose.prod.yml`.
- **Alerts.** BackendDown, TargetDown and HostDiskLow need no unpublished port, no start script and no volume removal.
- **Kubernetes.** `deploy/kustomize/README.md`, `docs/OPERATION.md` and `docs/ENVIRONMENTS.md` say that a restart of the database's pod loses the
  database (#2489), and that this installation must not hold an office's data. The warning stands before the first `kustomize build` of an
  overlay or `kubectl apply`, whichever comes first: above "Quick start" in the README, at the top of "Staging deployment
  (Kustomize)" in OPERATION, and above the render and apply steps in ENVIRONMENTS (lines 98-103). Notaire's record does the same
  for `docs/200-architecture/209-deployment/README.md` and `docs/300-development/DEPLOYMENT-PLAN.md`.
- **`scripts/start-infra.sh`** and the troubleshooting page, when the application network is missing, name the production command
  for an office and the start script for development. In `docs/OPERATION.md`, "Prometheus cannot scrape the backend" marks its two
  commands on port 8080 as development and points to the BackendDown alert for production.
- Tests hold all of this.

Unchanged: the manifests, the Prometheus alert rules, the scripts' behaviour, the backup check, `check-infra.sh`. The runbook still says that no on-call rota is configured
and claims no drill (#288).

### The new steps

All commands run in the folder of the installation: Compose takes the project, and so the volume, from the folder name. The
runbook says so first, because the same command in another folder would start an empty database. Below, `PROD` stands for
`docker compose -f docker-compose.prod.yml --env-file .env`, and `HEALTH` for
`curl -fsS --max-time 10 --retry 12 --retry-delay 5 --retry-connrefused http://localhost/actuator/health`. The documents write both out in full.

| Where | Steps |
|---|---|
| Application health is not OK | `curl -fsS http://localhost/actuator/health`; `PROD ps -a`; `docker logs notary-backend --tail 200`; `PROD restart backend` (skip it only if `ps -a` shows no backend); `PROD up -d --wait --wait-timeout 180 backend`; `PROD restart reverse-proxy`; `PROD up -d --wait --wait-timeout 180`; `HEALTH` |
| Postgres is not accepting connections | `docker ps -a --filter name=notary-postgres`; `docker logs notary-postgres --tail 200`; `PROD up -d --wait --wait-timeout 120 postgres`; `PROD exec -T postgres sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'`; `PROD up -d --wait --wait-timeout 180`; `HEALTH`. The page says in words never to delete the volume; it does not show the command, because its own test rejects it |
| Checklist | the health curl through port 80 returns 200; `PROD ps` shows the four services running; the panels line and the owner line stay |
| BackendDown | the target's state and error at `http://localhost:9090/targets` instead of a curl to port 8080; health through port 80; the log; `PROD restart backend`; for a 401, `PROD up -d --force-recreate backend`, then recreate Prometheus as today |
| TargetDown | restart that container; if the application network is missing, `PROD up -d`, then `bash infra/scripts/start-infra.sh` |
| HostDiskLow | `docker system df`; `docker image prune` and `docker builder prune`; look for large logs. No volume command, no `docker system prune`, no `docker container prune` (stopped containers are evidence and may be the office's), no `-a` (it would remove the image a rollback needs) |

- `check-infra.sh` reads port 8080, so it cannot exit 0 on production. The checklist stops asking for it. It stays in the panels
  scenario as the way to see the state of the observability stack, with a line that its application section is for development.
- Development keeps one line in the runbook: use `bash workspace/stack/start.sh`, never on an office's installation.
- **The steps wait, with a limit; the operator does not guess.** `up -d --wait` returns when the services are healthy, and fails
  when its time is up. A plain `up -d` or `restart` returns before that, so the next check could fail on an installation that is
  recovering well. `HEALTH` repeats while the proxy answers 502 or 503, because the container's own check does not look at the database
  and the backend may still be reconnecting. A step that reaches its limit has failed: read the log again and escalate.
- **The two scenarios are straight lines.** Each step is one inline command, run in order. The first application step is a plain curl without a
  repeat: it shows the fault, so the page says that it is expected to fail there and that the operator goes on. The proxy is
  always restarted, because Nginx may keep the old address of the backend; the application is already down at that moment.

### Build order

1. Red: the tests below, with the corrections named after the test plan. 2. The documents and the message of `start-infra.sh`. 3. Copy the changed files into `notaire/infra/` and run
`tests/test_production_recovery.py` there, beside the production compose file. Notaire's record holds the delivery order: Notaire's
start script merges first, then this repository with a merge commit and a tag, then Notaire's pin.

### Engineering rules

- **Hot path (rule 1):** none.
- **Less code (rule 2):** the old commands go; no step is written twice, the alerts point to the runbook for the full recovery.
- **Bugs to pin (rule 3):** the runbook runs the development script on production; two alerts do the same or use a closed port;
  HostDiskLow removes volumes; the Kubernetes pages do not warn. Each gets a test named after it.
- **Invariants (rule 4).** `docs/INVARIANTS.md` does not exist here, so none is reserved. No operating document deletes a volume. No
  production step uses a port that `docker-compose.prod.yml` does not publish. The test checks every page and every step.

## Acceptance scenarios

The numbers are those of the intent. This repository proves 9 to 13 and its part of 16. The others are proved in Notaire.

1. WHEN data exists and the stack starts with any option except `--reset`, or through `start-all.sh` THEN no volume is removed AND the output says the data was kept.
2. WHEN a record is saved in a development installation and the stack is stopped and started again THEN the record is still there.
3. WHEN the development start script runs on a production installation THEN it changes nothing, exits non-zero AND names the production command.
4. WHEN the configured credentials cannot open the existing data and the stack starts THEN it fails with a message that says so, keeps the data AND does not suggest a reset.
5. WHEN the reset runs on a development installation THEN only that installation's volumes are removed, the output names them AND the stack starts empty.
6. WHEN the start script gets an unknown or mistyped option THEN it exits non-zero AND starts, stops and removes nothing.
7. WHEN the reset runs on a production installation that is running, stopped or reduced to its data volume THEN it refuses, exits non-zero AND stops or removes nothing.
8. WHEN the reset runs and the data's installation cannot be identified, or Docker does not answer the check THEN it refuses, says why AND removes nothing.
9. WHEN the document test runs over the current operating documents of notaire and infrastructure THEN no step to start, stop, recover, roll back or free disk space deletes a volume.
10. WHEN an operator reads in the Kubernetes documents how to deploy THEN they say before the command that a pod restart loses the database.
11. WHEN Postgres is stopped in a production compose installation and the operator follows the runbook THEN Postgres is back with the same data AND health is confirmed through the proxy port.
12. WHEN the backend is unhealthy in a production compose installation and the operator follows the runbook THEN every step can be run without an unpublished port or the development start script.
13. WHEN a production operator follows the recovery checklist and the BackendDown, TargetDown and HostDiskLow alerts THEN no step needs an unpublished port, the start script or a volume removal.
14. WHEN an office follows the installation manual to the start command THEN that command is the production one.
15. WHEN a gate that needs an empty database runs THEN it asks for the reset explicitly AND passes as before.
16. WHEN any other script that removes volumes runs THEN it reaches only the throwaway project it created.

## Test plan

| Scenario | Test |
|---|---|
| Scenario 1 | in Notaire: `workspace/tests/test_stack_installation.py` |
| Scenario 2 | in Notaire: `workspace/tests/test_stack_data_lifecycle.py` |
| Scenario 3 | in Notaire: `workspace/tests/test_stack_installation.py` |
| Scenario 4 | in Notaire: `workspace/tests/test_stack_data_lifecycle.py` |
| Scenario 5 | in Notaire: `workspace/tests/test_stack_data_lifecycle.py` |
| Scenario 6 | in Notaire: `workspace/tests/test_stack_installation.py` |
| Scenario 7 | in Notaire: `workspace/tests/test_stack_installation.py` |
| Scenario 8 | in Notaire: `workspace/tests/test_stack_installation.py` |
| Scenario 9 | `tests/test_incident_runbook.py`: every tracked page except change records and dated reports; no command deletes a volume |
| Scenario 10 | `tests/test_incident_runbook.py`: every current page that shows `kubectl apply` or `kustomize build` of an overlay, found by the command, warns before the first of either, and the warning names the pod restart, the loss and the office. Today it finds `deploy/kustomize/README.md`, `docs/OPERATION.md` and `docs/ENVIRONMENTS.md`. In Notaire, `docs/tests/test_operating_documents.py` holds the same rule, and checks that `docs/300-development/DEPLOYMENT-PLAN.md` links to the section of `docs/200-architecture/209-deployment/README.md` that warns |
| Scenario 11 | `tests/test_production_recovery.py`: writes a row, stops Postgres, runs the runbook's own commands in order, reads the row, checks health through the proxy. Every command must exit 0. The waits are the runbook's (`up -d --wait` with a limit before `pg_isready`, `HEALTH` at the end); the test adds none |
| Scenario 12 | `tests/test_production_recovery.py`: stops the backend and runs the application steps in order. The first one, the health curl, **must fail** with exit 22 (the proxy answers 502 or 504); **every later step must exit 0**, the last health check included. The waits are the runbook's; the test adds none; `tests/test_incident_runbook.py`: no port 8080, 5432 or 3000, no start script in the production steps |
| Scenario 13 | `tests/test_incident_runbook.py`: the same rule on the checklist and the three alerts |
| Scenario 14 | in Notaire: `docs/tests/test_operating_documents.py`: the manual's link has an anchor, and only the section it names is read |
| Scenario 15 | in Notaire: `workspace/tests/test_gates_reset_stack.py` |
| Scenario 16 | `tests/test_incident_runbook.py`: scans the scripts; only `tests/resilience_docker.py` and `tests/test_production_recovery.py` remove volumes, and only of their own project |

`test_production_recovery.py` works on a changed copy of Notaire's production compose file: throwaway project, own container names, a free
port, and the pinned Nginx image in place of the backend and the frontend. The copy keeps the real health checks, which call port 8080 in
the backend and port 3000 in the frontend, so the two stand-ins must answer there: the test writes a small Nginx
configuration in its temporary folder and the copy mounts it, read-only, in those two services. On 8080 it answers `/actuator/health` and
`/actuator/health/liveness` with 200 and `{"status":"UP"}`; on 3000 it answers `/` with 200. Without it `up` never
gets a healthy backend, and scenarios 11 and 12 stop before the first step of the runbook. That mount is the only thing the copy adds. It takes the commands from the runbook, so the page
and the test cannot differ. It needs Notaire beside it and Docker: in a clone of this repository alone it is skipped by name, and in
Notaire's CI a missing Docker is a failure.

### Corrections for Red

The tests are on the branch. Red corrects these points in them and keeps the rest:

1. **Scenario 12**, `run_runbook_commands` in `tests/test_production_recovery.py`: it requires exit 0 from every command. The application scenario passes
   a flag that says its first command must be the health curl and must exit 22. If that command succeeds, the test fails, because the fault
   was not there. Every later command must exit 0. The Postgres scenario does not pass the flag.
2. **Scenarios 11 and 12**, the same file: the waits come from the runbook, so the test has no sleep or repeat of its own between or after its steps. The
   time limit of one command goes from 120 to 300 seconds, above the longest limit in the runbook. `setUp` starts the stack with
   `up -d --wait --wait-timeout 180` and checks that health through the proxy answers 200 before a test stops anything; without that, a first
   check that fails proves nothing. `tests/test_incident_runbook.py` requires, without Docker, that in both scenarios every `up -d` has `--wait` and
   `--wait-timeout`, that the step after a `restart` is such an `up`, and that the last command is `HEALTH`.
3. **Scenarios 11 and 12**, the same copy of the compose file: the stand-ins answer on ports 8080 and 3000, as described above.
4. **Scenario 14**, in Notaire: `docs/tests/test_operating_documents.py` accepts the link with its anchor and reads only that section. Notaire's record has the detail.

`test_incident_runbook.py` expects the old commands today (`curl http://localhost:8080/actuator/health`). It changes to the new ones; its checks on
the rota, the drill, the headings and the log commands stay.

For scenario 10 it searches every tracked Markdown page, except change records, dated reports and the changelog, for
`kubectl apply`, or for `kustomize build` with a path under `overlays/` as its argument. It has no list of pages. It fails if it finds none, because
this repository holds the deploy steps: an empty search would prove nothing. A sentence that only names the tool does not count, such
as line 154 of `docs/OPERATION.md`, which says what `validate-manifests.sh` runs.

## Traceability

- Issue #2612 → CU77 → scenarios 9 to 13 and 16 → the tests above → this repository's pull request and `infra-v*` tag → Notaire's pin and
  changelog.
- Related, not changed: #288 (runbook), #1044 (production compose), #2489 (Kubernetes storage), #256 (backup).

## Decision

The runbooks are written for production, the installation that holds an office's data, with plain Compose commands and the one
port it publishes. Not chosen: a recovery script, because it would be one more thing that can start or stop an office's stack; two full
sets of steps, one for each kind of installation, because a person under pressure would pick the wrong one; making `check-infra.sh` work on
production, because the checklist does not need it.

## Threats

| Threat | What stops it | Proof |
|---|---|---|
| An operator follows a page and erases the office's records | no operating page deletes a volume or names the development script for production | scenarios 9 and 13 |
| An operator runs the right command in the wrong folder and sees an empty database | the runbook says first to use the installation's folder | scenario 11 reads the row back |
| An office is put on Kubernetes and loses its records at a restart | the warning before the command | scenario 10 |
| Someone publishes port 8080 to make a step work, and opens the operations endpoints | no step needs it | scenario 12 |

The change gives nobody a right they did not have. What remains: the database on Kubernetes is still on temporary storage (#2489).

## Write set

- `docs/INCIDENT-RUNBOOK.md`
- `docs/ALERT-RUNBOOKS.md`
- `docs/OPERATION.md`
- `docs/ENVIRONMENTS.md`
- `deploy/kustomize/README.md`
- `scripts/start-infra.sh`
- `tests/test_incident_runbook.py`
- `tests/test_production_recovery.py`
- `.aisdlc/changes/recovery-keeps-office-data.md`

## For a person before the build

**Decided: `verify.sh` runs the runbook test, and a person adds the line.** Red asked this on 2026-12-28. The red gate needs
`verify.sh` to fail before the build, and `verify.sh` does not run `tests/test_incident_runbook.py`, so today it passes and proves nothing about this
change. No agent may write that file, and no stage of this plan does.

File: `verify.sh`. Add this one line after line 31 (`python3 tests/test_resilience_copies.py`) and before line 32
(`python3 tests/resilience_docker.py`):

```bash
python3 tests/test_incident_runbook.py
```

- **When:** on the branch `factory/NOTA-2`, before Red runs again. At `4c241166c524` it is still missing. The new tests are already there, so `verify.sh` then fails on them (5 of 7 fail),
  which is what the red gate expects. It passes again once the documents are corrected.
- **Why this place:** the test takes under a second and needs neither Docker nor Notaire. The script stops at the first failure, so
  the test must come before the slow Docker one.
- **Not chosen:** moving these tests into a file that `verify.sh` already runs. It would turn the gate red without a person's
  decision on what the gate runs, and the runbook test of #288 would still never run in this repository's CI.
- **Until the line is there,** Red cannot pass its gate in this repository. No agent works around it, and Red has nothing left to ask about it.

`test_production_recovery.py` needs no line: it needs Notaire beside it, and Notaire's CI runs every test of `infra/tests`.

## Open questions

- [not blocking] The Plan stage could not reach Docker, so no step was tried on a running production installation. Scenarios 11 and 12 do it.
- [not blocking] The ServiceDown alert also ends with `check-infra.sh`, which cannot pass on production. The intent does not name it, so it is
  left as it is.
