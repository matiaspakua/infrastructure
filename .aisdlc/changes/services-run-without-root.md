# The four Kubernetes services run without root, on a read-only file system and with no extra privileges

Issue: #2641 (factory intent NOTA-22). Use case: CU77, Operations Monitoring and Incident Management.
Second record, for the version, the specification and the documents of Notaire:
`notaire/docs/openspec/changes/services-run-without-root.md`.

## Why

`deploy/kustomize/base` declares no `securityContext` at all. The database, the backend, the frontend and the proxy run
with whatever user, file system and privileges their images choose. Whoever takes over one of them can write anywhere in
the container, keep a changed program there and use the capabilities of the runtime.

Measured on `deploy/` at `2611717` with Trivy 0.75.0 and no suppression: **12 HIGH, 0 CRITICAL**.

| Rule | What it says | Findings |
|---|---|---|
| KSV-0014 | the root file system can be written | 4, one per service |
| KSV-0118 | the default security context is used | 8, pod and container of each service |

The repository has no test for this, no cluster has ever run these manifests in CI, and
`tests/test_staging_kustomize.py` skips in silence when `kustomize` is missing.

## What changes

- The base declares five restrictions for each of the four services: a user that is not root, a read-only file system, no
  privilege escalation, no capabilities, the default system call filter. Both overlays inherit them and loosen none.
- Each place a service writes to is declared, one by one, with its reason.
- The verification fails, naming service and restriction, when one is missing or looser in the base or in an overlay.
- One command starts the four services on a throwaway cluster, checks them, says PASS or FAIL with service and reason, and
  removes the cluster. CI runs it.
- The operation page explains the update, the copy to take first, how to see the restrictions and how to undo.

Unchanged: `deploy/kustomize/base/nginx.conf`, the one copy that the compose also uses, its routes, public port 80, the Services, the
image versions (ADR-017), the production compose installation, the database's temporary storage.

Out of scope: the release security check (NOTA-19); persistent storage and keeping the office's Secret (NOTA-15);
suppressing or lowering a finding; the same restrictions for the production compose; network, resource and token limits;
admission enforcement; automatic deployment; Notaire's features, API and schema.

### How it works

| Service | User:group | Declared writable places | Reason |
|---|---|---|---|
| postgres | 999:999 | `/var/lib/postgresql/data` (the volume that exists today); `/var/run/postgresql` (`emptyDir`) | the database files; the socket and its lock |
| backend | 1000:1000 | `/tmp` (`emptyDir`) | Tomcat's work folder, uploads in transit, the font cache of the PDF library |
| frontend | 1001:1001 | none | nothing known; see below |
| reverse-proxy | 101:101 | `/tmp` (`emptyDir`) | pid file and temporary bodies, already set there by `nginx.conf` |

The ids are those of the images: read in the two Dockerfiles of Notaire and in the sources of the official images. Docker
was not reachable from the Plan stage, so **nothing in this table was observed in a running container**. The first job of
the cluster check is to observe it. A place is added only when the check shows a refused write that the service needs. The
candidate is `/app/.next/cache` of the frontend. Each place goes in the manifest, the list of the tests and the page.

**Where it is declared.** `runAsNonRoot`, `runAsUser`, `runAsGroup` and `seccompProfile: RuntimeDefault` on the pod;
`readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false` and `capabilities.drop: [ALL]` on each container.

**Port 80 without root.** The pod of the proxy sets the sysctl `net.ipv4.ip_unprivileged_port_start` to `80`. It is on
Kubernetes' list of safe sysctls and applies only inside that pod's network. `nginx.conf`, the container port and the
Service stay as they are, so the compose installation is not touched.

**The database's first start.** A new `emptyDir` belongs to root. User 999 cannot make it private, and PostgreSQL refuses
a data folder that belongs to another user. The container gets a short `command` that chooses the folder and then
`exec`s the image's own `docker-entrypoint.sh postgres`:

| What the volume holds | What it does |
|---|---|
| nothing, or only `lost+found` | creates the database in `<volume>/pgdata`, a folder user 999 owns |
| `PG_VERSION` at the root (written before this change) | opens it where it is |
| `pgdata/PG_VERSION` (written by this change) | opens it there |
| both | stops with a message; it does not choose |
| something else and no `PG_VERSION` | stops with a message; it never creates an empty database beside an old one |

**Update of the database.** `strategy: Recreate`, so that two database pods never open one volume.

**Undo.** The previous release starts as root and accepts files of user 999. Going back also brings back the rolling
update, so the page first scales the services to 0 and waits. A volume first written by the hardened version keeps its
files in `pgdata/`, and there the previous release needs `PGDATA=/var/lib/postgresql/data/pgdata`. The page
gives the command that tells which case it is, to run before undoing:
`psql -tAc 'show data_directory'` in the database pod.

**The cluster check**, `scripts/cluster_check.py`, Python with PyYAML only:

1. Needs `kind`, `kubectl`, `kustomize` and Docker. If one is missing, or the previous release is not in the git history,
   it prints `NOT RUN: <reason>` and ends with a code that is neither that of PASS nor that of FAIL.
2. Creates a cluster with its own name and its own kubeconfig in a temporary folder. It never reads the user's context.
   It removes the cluster on every ending, signals included; a cluster it cannot remove is a FAIL that names it.
3. Loads the images named in `BACKEND_IMAGE` and `FRONTEND_IMAGE`, or else uses those of the overlay. The Secret is
   random, goes in by standard input, and is never printed. The placeholder Secret of the base is left out.
4. Three runs, each in its own namespace or cluster:
   - **R1, empty, temporary storage.** All ready within 10 minutes, no restart in the next 10 (`--quiet-minutes`, 10 by
     default; the report states the value). In each container: `/proc/1/status` (user, no effective capability, no new
     privileges, filter active), root mounted read-only, a write outside the declared places refused, a write inside
     accepted. Then the user's path through the proxy's Service: page, sign-in, a person saved and read back, the
     index-book report as PDF, health 200, another operations path 404. It also runs the page's copy command and
     compares the counts of the restored copy.
   - **R2, lasting volume written by `infra-v1.1.2`.** Hardened version on it, pod recreated, then undo as on the page.
   - **R3, lasting volume first written by the hardened version.** Undo as on the page.

   R2 and R3 stop the backend, then compare the row count of every table and the whole of `flyway_schema_history`.
5. Reads the services' logs and events. A service that is not ready, restarts, or logs a refused write
   (`Read-only file system`, `EROFS`, `Permission denied`, `EACCES`) gives `FAIL <service>: <reason>`.

### Build order

1. **Red.** In `tests/_restrictions.py` and `tests/_cluster_check_cases.py`, imported by `tests/test_staging_kustomize.py`,
   which `verify.sh` already runs. They fail on today's manifests, naming service and restriction.
2. **Green, manifests.** The base only. The overlays need no edit.
3. **Green, check.** `scripts/cluster_check.py` with fake tools in the tests.
4. **Documents and CI.** `docs/OPERATION.md` and the pages that describe the manifests; in `ci.yml`, a manifest scan with
   Trivy 0.75.0 (`--severity HIGH,CRITICAL --exit-code 1`) and a `cluster` job: full git history, a checkout of Notaire to
   build both images, a limit of 60 minutes, also once a week, because a Notaire change can start to write elsewhere.
5. **First real run**, by CI or by a person with Docker. Its output becomes `docs/reports/<date>-cluster-check.md`. A
   stage without Docker leaves the file out and says so; it never writes numbers it did not see.
6. **Notaire**: its own record.

### Engineering rules

- **Hot path (rule 1):** none. No request passes through code this changes, so there is no measurement.
- **Less code (rule 2):** the base render in `ci.yml` that ends in `|| true` can go: it can never fail, and the tests
  render the base and both overlays. The new tests reuse the helpers of `test_staging_kustomize.py`, not a second copy.
- **Bugs to pin (rule 3):**
  - the 12 findings: `test_every_container_declares_the_restrictions`;
  - the silent skip without `kustomize`: `test_missing_kustomize_is_a_fail`;
  - the page's Secret command lacks `NOTAIRE_MFA_ENCRYPTION_KEY`: `test_page_secret_command_has_every_key`;
  - the page creates the real Secret and its next step overwrites it with the placeholders:
    `test_page_never_applies_the_placeholder_secret`. Only the page is corrected here; the manifest is NOTA-15's.
- **Invariants (rule 4).** The repository keeps no `docs/INVARIANTS.md`, so no number is reserved.
  - I1. Every container of the four services, init containers included, has the five restrictions in the base and in both
    overlays. Finite: the test goes through every case.
  - I2. The writable places in the manifests, in the tests' list and on the page are the same set.
  - I3. No lasting data is in a temporary place, except the database's volume as it is today (NOTA-15).
  - I4. The database never starts empty on a volume that holds something else. Finite: the five cases of the table above.
  - I5. The cluster check never says PASS for a step it did not run.
  - I6. Update, recreation and undo leave every row count and the migration history as they were.

## Acceptance scenarios

1. WHEN the staging or the production overlay is rendered THEN every container of the four services declares a user that is not root, a read-only file system, no privilege escalation, no capabilities and the default system call filter.
2. WHEN Trivy 0.75.0, with no suppression, scans the Kubernetes manifests in infrastructure, and in notaire at its new pin, THEN it reports no HIGH or CRITICAL finding, and KSV-0014 and KSV-0118 go from 12 to 0.
3. WHEN each of the four services running on a cluster is inspected THEN its process is not root and a write outside its declared places is refused.
4. WHEN the release is applied to an empty cluster with a throwaway Secret THEN all four services are ready within 10 minutes and none restarts in the next 10.
5. WHEN a user goes through the reverse proxy of the hardened services THEN the page opens, sign-in works, a record is saved and read back, and a report is produced.
6. WHEN the production compose installation starts with the shared proxy configuration THEN page and API answer on port 80 and, of the operations endpoints, only the health one is reachable.
7. WHEN the hardened database starts on a lasting volume written before this change, and its pod is then recreated, THEN the row count of every table and the migration history are unchanged.
8. WHEN the change is undone on a lasting volume as the operation page says THEN the services start and every record is still there.
9. WHEN an operator with a database on temporary storage follows the update steps THEN the page says the update erases it and asks for a verified copy before anything is applied.
10. WHEN a restriction is removed or loosened for one service, in the base or in an overlay, THEN the repository's verification fails and names the service and the restriction.
11. WHEN a service does not start or is refused a write it needs THEN the cluster check ends in FAIL and names the service and the reason; WHEN there is no cluster THEN it reports not run, never PASS.
12. WHEN the operation page's list of users and writable places is compared with the manifests THEN they match, and the page gives the command that shows the restrictions are active.

## Test plan

Without a cluster, in every run of the verification (S). On a throwaway cluster, in CI's `cluster` job (C).

| Scenario | Test | On the current code |
|---|---|---|
| Scenario 1 | S `test_every_container_declares_the_restrictions`: base, staging, prod × 4 services × 5 restrictions, with pod and container values combined as Kubernetes does; also refuses `privileged` and the host's network, processes and IPC | fails: nothing is declared |
| Scenario 2 | CI step `manifest scan`, Trivy 0.75.0; S `test_ci_scans_the_manifests` (version, severities, exit code) and `test_no_finding_is_suppressed` (no `.trivyignore*`, no `trivy:ignore`). Notaire: same tree at the same SHA, scanned with the same command at delivery | the scan gives 12 HIGH; the first test fails, the second passes |
| Scenario 3 | C run R1, `inspect` step on each service | fails: no check exists; the services declare nothing |
| Scenario 4 | C run R1, `ready` and `quiet` steps | fails: no check exists |
| Scenario 5 | C run R1, `user path` step | fails: no check exists |
| Scenario 6 | S `tests/test_ingress_actuator.py` and `tests/test_prod_compose.py`, as they are; S `test_proxy_keeps_port_80_and_the_shared_file`. Full proof: the factory's e2e check, with the production compose on the full system | pass, and must still pass |
| Scenario 7 | C run R2; S `test_database_folder_is_chosen_by_what_the_volume_holds`: runs the manifest's own command on temporary folders with a fake entrypoint, five cases; S `test_two_database_pods_never_share_a_volume` | fail |
| Scenario 8 | C runs R2 and R3, `undo` step; S `test_page_undo_stops_the_services_first` and `test_page_undo_covers_both_folders` | fail |
| Scenario 9 | S `test_page_asks_for_a_verified_copy_before_applying`: warning, copy and its verification come before the first `kubectl apply` of the update | fails |
| Scenario 10 | S `test_a_missing_restriction_names_service_and_restriction`: 4 services × 5 restrictions, removed and loosened, in the base and in each overlay (temporary copies), plus an added init container without them; S `test_missing_kustomize_is_a_fail` | fail |
| Scenario 11 | S, with fake `kind`, `kubectl` and `docker`: `test_service_not_ready_is_a_named_fail`, `test_restart_is_a_named_fail`, `test_refused_write_is_a_named_fail`, `test_no_cluster_is_not_run`, `test_cluster_is_removed_on_every_ending`, `test_cluster_left_behind_is_a_fail`, `test_user_context_is_never_used`, `test_secret_is_never_printed` | fail: no check exists |
| Scenario 12 | S `test_page_matches_the_manifests` (both directions) and `test_page_shows_the_restrictions_command`; C run R1 runs that command as the page gives it | fail |

The command for scenarios 3, 4, 5, 7, 8 and 11 on a real cluster, in the infrastructure checkout:

```bash
BACKEND_IMAGE=notaire-backend:local FRONTEND_IMAGE=notaire-frontend:local python3 scripts/cluster_check.py
```

It takes more than 20 minutes, most of it the 10 quiet ones, so it belongs to CI or to a person, not to a stage.

## Traceability

- #2641 / NOTA-22 → CU77 → scenarios 1 to 12 → the tests above → commit on `factory/NOTA-22` of this repository → its
  pull request, merged first and **with a merge commit**, so that the SHA Notaire names stays reachable → a new
  `infra-v*` tag, created by the Owner → Notaire's record and pull request.
- Threats T1 to T9 → the tests named in their table → SR-19 in Notaire's threat model.
- Decision → ADR-039 in Notaire.
- Evidence in hand: Trivy 0.75.0 on `deploy/` gives 12 HIGH and 0 CRITICAL. On a copy outside the repository with the
  declarations of this plan it gives 0 and 0, and both overlays render.
- Evidence still to come: the first real run of the cluster check and its dated report.
- Rollback: the undo steps of the operation page, back to `infra-v1.1.2`. No schema change.

## Decision

**Context.** Two of the four images are not ours, and each expects to start as root: PostgreSQL to take its data folder,
nginx to open port 80. `nginx.conf` is shared with the production compose, and a test allows one copy only. A volume
written before the change must open, and the change must be reversible.

**Chosen.** Declare the restrictions in the base. Keep both official images at their versions, each started as its
own user. Open port 80 with the pod's safe sysctl. Choose the database folder by what the volume holds.

**Consequences.** A cluster older than Kubernetes 1.22, or one whose policy forbids that sysctl, refuses the proxy's pod;
the page says so. The folder of the database depends on which version first wrote the volume, and the undo steps must ask.
An update stops the database for a moment. A later service or init container must declare the restrictions or the
verification fails.

| Not chosen | Why |
|---|---|
| A high port for the proxy | changes the file the compose uses, or needs a second copy of it |
| The capability to open low ports | "no capabilities" would no longer be true |
| An init container that runs as root to take the volume | one container of the service would be root |
| `PGDATA` always in a subfolder | a volume written before would look empty, and a new database would start beside the old one |
| `fsGroup` for the database | does not change the owner, and can rewrite the permissions of existing files |
| Unprivileged variants of the images | another publisher and other pins, with nothing gained |
| Restrictions in each overlay | two copies that can differ; the base alone would stay open |
| A person adds a new test file to `verify.sh` | not needed: a file it already runs imports the new cases |

## Threats

| Id | Threat | Control | Proof |
|---|---|---|---|
| T1 | Whoever takes over a service acts as root, and a fault in the runtime gives them the node | user not root, no capabilities, system call filter | scenarios 1 and 3 |
| T2 | A changed program is left in the container | read-only file system; the declared places hold no program | scenarios 1, 3 and 12 |
| T3 | A program with the setuid bit gives root back | no privilege escalation | scenarios 1 and 3 |
| T4 | An overlay or a new container loosens a restriction unseen | the test covers what each overlay renders, not the source | scenario 10 |
| T5 | The sysctl opens low ports for the node | it applies only to the pod's network; the host's network is refused by the test | scenario 1 |
| T6 | The database starts empty beside the old one and the office believes its records are lost | the five cases of the folder choice; two of them stop | scenario 7 |
| T7 | The check runs against a real cluster | its own cluster name and kubeconfig | scenario 11, `test_user_context_is_never_used` |
| T8 | A password reaches a log or the report | random Secret by standard input, removed with the cluster | scenario 11, `test_secret_is_never_printed` |
| T9 | A check that did not run is taken as passed | NOT RUN has its own ending; a missing `kustomize` fails | scenarios 10 and 11 |

What remains, and why: Trivy keeps one MEDIUM (KSV-0117, a port below 1024) and LOW findings about ids below 10000 and
resources; none is suppressed. An attacker can still write in the declared places. The compose installation stays as it is.
Data on temporary storage is still lost with the pod, and the base still carries a placeholder Secret (NOTA-15).

## Write set

- `deploy/kustomize/base/postgres-deployment.yaml`
- `deploy/kustomize/base/backend-deployment.yaml`
- `deploy/kustomize/base/frontend-deployment.yaml`
- `deploy/kustomize/base/reverse-proxy-deployment.yaml`
- `deploy/kustomize/README.md`
- `scripts/cluster_check.py`
- `tests/_restrictions.py`
- `tests/_cluster_check_cases.py`
- `tests/test_staging_kustomize.py`
- `.github/workflows/ci.yml`
- `docs/OPERATION.md`
- `docs/ENVIRONMENTS.md`
- `docs/DEFINITION.md`
- `docs/PREPARATION.md`
- `docs/reports/*-cluster-check.md`
- `.aisdlc/changes/services-run-without-root.md`

## Open questions

- [not blocking] The ids, the writable places and the first start of the database were read in sources, not observed: Docker was not reachable from this stage. If the first real run shows something else, the manifests, the tests' list and the page change together.
- [not blocking] Who makes the first real run, CI or the Owner? The plan assumes CI's `cluster` job, and that a person adds the dated report from its output.
- [not blocking] The images `0.12.0` named in the overlays were not found in the registry on 2026-12-06 (`docs/reports/2026-12-06-infra-validation.md`). The check therefore builds them from Notaire. An operator needs published ones.
- [not blocking] The `cluster` job must read `matiaspakua/notaire` to build the images. If the repository is private, a person gives the job a read-only token.
- [not blocking] For NOTA-15: a storage class that hands out volumes owned by root and closed to others would need a group for the database. The check covers the open volumes of `kind`.
- [not blocking] The next version is assumed to be `infra-v1.2.0`, because the behaviour changes. The Owner decides.
