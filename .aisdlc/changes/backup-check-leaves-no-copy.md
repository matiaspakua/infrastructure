# The backup check leaves no copy of the office's data behind, however it ends

Issue: #2632 (factory intent NOTA-20). Use case: CU75, Database Management and Migrations.
Second record, for the version Notaire uses: `notaire/docs/openspec/changes/backup-check-leaves-no-copy.md`.

## Why

`scripts/resilience-check.sh` makes two full copies of the office's database: a dump file and a test database.
Each holds people, deeds, payments and the audit trail. Read in the code at `ca0d808`:

- The dump is deleted only after a good restore. When `pg_restore` fails, the script drops the test database and
  leaves the dump.
- `pg_dump`, `CREATE DATABASE` and the two count queries run bare under `set -e`. When one fails, the script stops
  without printing `resilience_result=FAIL`, and leaves what it had made.
- Nothing handles Ctrl-C, a stop request or a closed terminal. `docker exec` does not stop the program inside the
  container, so a dump or a restore can go on after the script has gone.
- Since #2611 (`infra-v1.1.1`) the dump sits in `/var/lib/postgresql/data`, which is the `postgres_data` volume. It
  survives a restart and a new container.
- Two checks at once share both names. `RESTORE_DB` may name the application's own database, which is then dropped.

## What changes

- **There is no dump file any more.** `pg_dump` is piped straight into `pg_restore`. The bytes are counted on the
  way, so `dump_bytes` keeps its meaning. The only copy is the test database.
- **The copying runs in its own short-lived container**, `<postgres container>-resilience-copy`. Removing that
  container ends the dump and the restore at once.
- **One exit path.** Success, any failed step, Ctrl-C, a stop request and a closed terminal all go through the same
  removal. It then looks whether anything remains.
- **The copy is removed before the restart exercise**, as soon as the counts are read.
- **PASS needs proof.** If something remains, or its absence cannot be confirmed, the result is FAIL. The message
  names what remains and gives the command that removes it.
- **One check at a time** for each database container. The second stops with a clear message and touches nothing.
  A check that was killed never blocks the next one.
- **Leftovers go first.** A new check removes an old copy container, test database and dump file before it copies.
- **The test database's name is checked before anything is touched.** The application's database is refused.
- **The operation guide** says what is copied, that nothing remains, and how to find and remove a leftover.

Unchanged: the result lines, their names and order, exit code 0 on PASS, the restart exercise and how its times are
measured, the environment variables, the application, its API and its schema.

Out of scope: daily encrypted backups (NOTA-12); erasing disk blocks or the database's write-ahead log beyond
deletion; comparing every table after the restore.

### How it works

Order of a run. Steps 1 and 2 change nothing.

1. **Name.** `RESTORE_DB` must match `^[a-z_][a-z0-9_]{0,62}$`, and must not be `$PGDB`, `postgres`, `template0` or
   `template1`. SQL uses it in double quotes. Upper case is refused, because PostgreSQL folds an unquoted name:
   `Notaire` would mean `notaire`.
2. **Waiting.** Both containers present, API UP, PostgreSQL ready: as today.
3. **Lock.** Start `docker run -i --rm --pull never --network none --name <postgres container>-resilience-lock` with
   the image the database container already uses (`docker inspect -f '{{.Image}}'`) and `cat` as its program. Its
   standard input is a named pipe in `$WORKDIR` that only the script holds open. Docker allows a name once, so this
   is the lock, for every user, checkout and `TMPDIR` of the machine. When the script dies in any way the pipe
   closes, `cat` ends and the container goes.
   - Name taken and the container is running: another check is in progress. Stop.
   - Name taken and still `created` after 5 seconds, or `exited` or `dead` (a power cut): `docker rm` it **without
     `-f`**, which refuses a running one, and try once more.
   - Any other error: FAIL with Docker's message. Do not go on without the lock.
4. **Leftovers.** `remove_copies` (below).
5. **Copy.** `docker run --rm --pull never --network container:<postgres container> --name …-resilience-copy`, with
   `PGAPPNAME=notaire-resilience-check`, runs in one `bash -c`: `CREATE DATABASE`, then
   `pg_dump -Fc | (count the bytes) | pg_restore --no-owner --exit-on-error`. The status of each program is read
   from `PIPESTATUS`, so the message names the step that failed. A `pg_dump` ended by SIGPIPE means the restore failed.
6. **Counts.** The two `flyway_schema_history` queries, each through `fail` when it does not answer.
7. **`remove_copies`**, then the comparison of the counts, then the restart exercise, then the result lines.

`remove_copies` can run at any moment and any number of times:

1. `docker rm -f …-resilience-copy`, repeated until the `docker run` client of this run has ended, so a container
   that was still being created cannot appear afterwards.
2. `pg_terminate_backend` for the sessions named `notaire-resilience-check`, until `pg_stat_activity` shows none
   (30 seconds at most). Without this a `CREATE DATABASE` whose client is gone can still finish later.
3. `DROP DATABASE IF EXISTS "<name>" WITH (FORCE)`.
4. Delete `notaire-backup.dump` in the data directory (`infra-v1.1.1`) and in the container's own temp folder
   (`infra-v1.1.0`).
5. **Look:** no copy container, no row in `pg_database`, neither file. A question that gets no answer counts as
   "may remain". If PostgreSQL is down (a full disk can stop it), wait up to 30 seconds for it first.

Rules for the shell code, tried on this Mac's bash 3.2.57 with INT, TERM, HUP and KILL:

- Start each long Docker command in the background in its own process group (`set -m; … & set +m`) and `wait` for it.
  The trap then runs at once, and the terminal's Ctrl-C does not reach the Docker client. Close the lock's file
  descriptor for those children (`9>&-`).
- INT, TERM and HUP set the reason and exit with 130, 143 and 129. The EXIT trap does the work: ignore INT, TERM,
  HUP and PIPE first, `set +e`, remove, look, release the lock **last**, delete `$WORKDIR`, and only then print. A
  closed terminal makes `echo` fail, so nothing important may come after it.
- An interruption during `docker restart` waits for that command to end, so no container is left stopped.
- `resilience_result=PASS` is printed in one place, after the last removal has been confirmed.
- Only what the script itself started or named is ever stopped. No `kill -1` and no pattern kill.

### Build order

1. **Red.** `tests/resilience_standin.py`, then `tests/test_resilience_copies.py`. Run them on the current script and
   record which tests fail and why. The stand-in must run the current script to PASS first: otherwise a failure
   proves only that the stand-in is wrong.
2. **Red, with Docker.** `tests/resilience_docker.py`, the one command the owner runs by hand.
3. **Red, wiring.** Register the new tests in `tests/test_platform_cycle.py` and correct
   `test_docker_tests_report_not_run`, both as written in "How the verification runs the tests". **`verify.sh` is not
   changed**, by any stage. `bash verify.sh` must then fail on the current script.
4. **Green.** `scripts/resilience-check.sh`.
5. **Green, documents and CI.** `docs/OPERATION.md`, and the CI step `Backup check with Docker`, after `Module verify`:
   `REQUIRE_DOCKER=1 python3 tests/resilience_docker.py`.
6. **Notaire.** Its record. Copy the changed files into `notaire/infra/` (git does not record them there).

### Engineering rules

- **Hot path (rule 1):** none. The check is run by hand. Piping writes the data once instead of twice.
- **Less code (rule 2):** these go: `DUMP_PATH`, the `stat` call, `RESTORE_LOG` if the copy's output takes its place,
  and the three repeated `DROP DATABASE` blocks with their `|| true`. The script grows all the same: locking,
  interruption and looking did not exist.
- **Bugs to pin (rule 3):** the dump left by a failed restore (scenario 2); a failed step without a FAIL line
  (scenario 3); work that goes on after Ctrl-C (scenario 4); the dump in lasting storage (scenario 5); two checks that
  share their copies (scenario 8); the application's database accepted as the test database (scenario 10).
- **Invariants (rule 4).** This repository has no `docs/INVARIANTS.md`, so none is reserved. Tests prove:
  1. After any ending that lets the script run its exit path, no copy exists, or the result is FAIL and names it.
  2. PASS is never printed after a failed step, an interruption or an unconfirmed removal.
  3. No command that drops, deletes or stops ever names the application's database or a copy of another running check.
  4. A killed check never blocks a later one.
  5. A test that did not run is never counted as passed.

  1 to 3 are checked over the finite table of every step and every ending (Ctrl-C, stop request, closed terminal,
  failure of the step).

## Acceptance scenarios

1. WHEN the check succeeds on a healthy installation THEN no dump file and no test database remains in the container, its storage or the host.
2. WHEN the dump cannot be restored THEN the result is FAIL AND neither copy remains.
3. WHEN the disk is full, the test database cannot be created or a query fails after the restore THEN the result is FAIL AND neither copy remains, whole or partial.
4. WHEN Ctrl-C, a stop request or a closed terminal interrupts the check at any step THEN it never says PASS, its work in the container stops AND no copy remains or appears later.
5. WHEN the database's lasting storage is inspected during a check THEN it holds no dump file.
6. WHEN a check was killed by force or by a power cut and the next one starts THEN it removes what remained before it makes a new copy AND runs normally.
7. WHEN `infra-v1.1.1` left a dump file and the new check runs THEN that file is gone.
8. WHEN a second check starts during a check THEN the second stops with a clear message AND the first finishes with its own copy and result.
9. WHEN the check ends in any way THEN the application's database still exists with the same records as before.
10. WHEN the test database's name is the application's database THEN the check refuses before it changes anything.
11. WHEN a copy cannot be removed THEN the result is FAIL even if the restore worked AND the message names what remains and how to remove it.
12. WHEN the check succeeds THEN its result lines, their names and its exit code are the same as today's.
13. WHEN an operator reads the operation guide THEN it says what is copied, that nothing remains, and how to find and remove a leftover by hand.
14. WHEN the repository's verification runs THEN tests execute the script through each ending AND tests that need Docker are reported as not run when it is missing, never as passed.
15. WHEN the check runs from Notaire's checkout on the full system after delivery THEN it says PASS, leaves no copy AND the documents name the version in use.

## Test plan

**Without Docker: `tests/test_resilience_copies.py`**, run by `bash verify.sh` (see below). It runs the real script with a stand-in
`docker` and `curl` first on the `PATH` (`tests/resilience_standin.py`, not a test itself). The stand-in keeps
containers, files and databases in a temp folder and must behave like Docker where it matters:

- a program started by `docker exec` or `docker run` lives in its own session and **goes on when its client dies**;
- `docker rm -f` ends it, and a container name can be taken only once, also by two callers at the same moment;
- `docker run -i` gives end of input to its program when the client's input closes;
- `CREATE DATABASE` can finish after its client is gone, `pg_restore` fills the database bit by bit, and a full disk
  leaves a partial copy;
- a test can stop it at a named step, make that step fail, or refuse one removal;
- every call is logged, so a test can check order and that nothing touched the application's database.

It signals only process groups it started itself. The whole file should take about a minute, so waits are short.

**With Docker: one command**, run by the owner on the commit of Green:

```bash
REQUIRE_DOCKER=1 python3 tests/resilience_docker.py
```

It starts its own throwaway PostgreSQL 16.15, volume and health endpoint under unique names, never those of an
installation, and removes them at the end. It ends with one line,
`resilience_docker ran=<n> passed=<n> skipped=<n> failed=<n>`, after the name of each test that failed or did not
run. The exit code is 1 when one failed and, with `REQUIRE_DOCKER=1`, also when one was skipped. Without that variable and without
Docker, it prints `NOT RUN` for each test and exits 0. CI has Docker and runs the same command in a step of its own.
The file name has no `test_` prefix on purpose: Notaire runs `unittest discover` on this folder and hides
the output of files that succeed, so a skip there would look like a pass.

**How the verification runs the tests.** `verify.sh` decides whether a change passes, and the factory refuses it to
the Red stage. It stays as it is. It already runs `tests/test_platform_cycle.py`, whose `load_tests` adds the tests of
other files. NOTA-1 made that hook for its own Red stage (`24c5ccc`, on `main`), and this change uses it again:

- `load_tests` also adds `test_resilience_copies`, only when `pattern is None`. That is the case for
  `python3 tests/test_platform_cycle.py`, so `bash verify.sh` runs each new test and fails when one fails. Under
  `unittest discover`, as in Notaire, `pattern` is set and the file is found by its own name, so it runs once, not twice.
- `verify.sh` never starts the Docker tests. `test_docker_tests_report_not_run` prints their `NOT RUN` lines, the
  `ran=0 passed=0` line and the command that runs them, so the output of the verification shows that they did not run.
- That test hides Docker with a `PATH` that holds **only an empty temp folder**. As written by Red, the `PATH` keeps
  Python's own folder and `/usr/bin`. Docker is in the first on the owner's Mac and in the second on CI, so the test
  would start the real Docker tests and stop them after 20 seconds.

Tests marked D are in `resilience_docker.py`; the others are in `test_resilience_copies.py`.

| Scenario | Test that proves it | On the current script |
|---|---|---|
| Scenario 1 | `test_success_leaves_no_copy`: databases, container files, volume, `TMPDIR` and containers compared with before, and the copy is gone before the first `docker restart`; D `test_docker_success_leaves_no_copy` | Passes before and after: a guard |
| Scenario 2 | `test_failed_restore_leaves_the_dump`; D the same, with a table already in `template1` so that the real restore fails | Fails: the dump remains |
| Scenario 3 | `test_failed_step_leaves_no_copy_and_says_fail`: dump, create, restore on a full disk, each count query; D full disk (a small volume), create refused, history table missing | Fails: no FAIL line, copies remain |
| Scenario 4 | `test_interrupted_at_any_step_leaves_no_copy`: every step × INT, TERM, HUP, sent to the script alone and to its process group, output closed for HUP; looks again after the stand-in's late work would have ended; a second Ctrl-C during removal; D one interruption while creating, copying, counting and restarting | Fails: copies remain and work goes on |
| Scenario 5 | `test_no_dump_file_in_lasting_storage`: the stand-in's file log for the whole run; D the volume listed repeatedly while copying | Fails: the dump is there |
| Scenario 6 | `test_check_after_a_forced_kill`: SIGKILL at every step, then a normal run that passes and removes before it copies; a leftover lock container that is `created` or `exited`; D SIGKILL while copying, and `docker kill` of PostgreSQL for the power cut | Fails: the old dump stays when the next run stops early, and there is no lock |
| Scenario 7 | `test_dump_left_by_infra_v1_1_1_is_removed`, also when the new check then fails at its first copy step, and for the older place of `infra-v1.1.0`; D `infra-v1.1.1` place | Fails when the check stops early |
| Scenario 8 | `test_second_check_stops_and_first_finishes`: the second starts at each step of the first, restart included, with another `TMPDIR`; two started together: exactly one runs; the refused check removes nothing, neither the lock nor a copy, shown by the call log; D while copying and while restarting | Fails: both run |
| Scenario 9 | `test_application_database_is_never_touched`: checked after every case of scenarios 1 to 8, 10 and 11, by content and by the call log; D row counts and a checksum of each table before and after | Fails only for the case of scenario 10 |
| Scenario 10 | `test_refuses_the_application_database_as_test_database`: same name, other letter case, `postgres`, the templates, a quote, a space, 64 letters; the call log holds no change | Fails: the database is dropped |
| Scenario 11 | `test_copy_that_cannot_be_removed_is_a_fail`: database, file, copy container, and PostgreSQL not answering; the printed command is run in the stand-in and removes the leftover | Fails: no such message |
| Scenario 12 | `test_result_lines_are_the_same`: the six lines in order, only the numbers may differ, exit code 0; D `dump_bytes` equals the size of a `pg_dump -Fc -f` of the same data | Passes before and after: a guard |
| Scenario 13 | `test_operation_guide_covers_leftovers`: the section names the test database, says that nothing remains, and has the commands to find and to remove; those commands name the same things as the script | Fails: the section says none of it |
| Scenario 14 | `test_docker_tests_report_not_run`: runs `resilience_docker.py` without Docker: `ran=0`, `passed=0`, each test `NOT RUN`, exit 0, and exit 1 with `REQUIRE_DOCKER=1`; `verify.sh` runs `tests/test_platform_cycle.py`, and the tests that file loads include every test of `test_resilience_copies`; `ci.yml` has the Docker command with `REQUIRE_DOCKER=1` | Fails: CI does not run the Docker command |
| Scenario 15 | In the Notaire record: the check on the full system, and the version named the same everywhere | Not proved in this repository |

`tests/test_gate_tmpdir.py` stays as it is. In `tests/test_platform_cycle.py` only `load_tests` changes. Both must
still pass. The first refuses `/tmp/` in the script, so the old file of `infra-v1.1.0` is deleted with `cd /tmp && rm -f …` inside the
container. That rule protects temp files of the host, and this path is not one.

The factory's gates run the whole verification. Docker is not reachable from the line, so there the Docker tests are
reported as not run.

## Traceability

- #2632 / NOTA-20 → CU75 → scenarios 1 to 15 → the tests above → commit on `factory/NOTA-20` of this repository → its
  pull request, merged first and **with a merge commit**, so that the SHA Notaire names stays reachable → tag
  `infra-v1.1.2`, created by the Owner → Notaire's record and pull request.
- Threats T1 to T6 → the tests named in their table.
- Evidence still to come from a person: the output of the Docker command on the commit of Green.
- Rollback: go back to `infra-v1.1.1`. No data or schema changes. The old script brings the fault back.

## Decision

**Context.** A copy must not outlive the check, also when nobody is left to clean up. The script runs on the host, the
work runs in Docker, and the last step restarts PostgreSQL.

**Chosen:** no dump file, one container for the copying, and one container as the lock. What is never written needs no
removal. Docker itself ends the work and guards the name, so there are no process numbers to go stale.

**Consequences.** Two small containers exist during a check. They use an image that is already there. The restore is
read from a pipe, which `pg_restore` supports for this format as long as it does not run in parallel. If a full disk
stops Docker from starting a container, the check says FAIL before it has made or removed anything; the guide has the
manual command for that case.

| Not chosen | Reason |
|---|---|
| Keep the dump file and move it to the container's own temp folder | A second copy to remove at each ending; it stays after a forced kill until the next check |
| Keep the dump on the host | It puts the office's data in one more place |
| `docker exec` in the database container and stop the programs there | `docker exec` passes no signals, the image may lack `pkill`, and a start and a stop can cross |
| A lock file on the host | Users, checkouts and `TMPDIR`s differ; macOS has no `flock` command; a process number can go stale |
| A PostgreSQL advisory lock | It is lost when the check restarts PostgreSQL, and a second check could start there |
| Two new lines in `verify.sh` (the first version of this plan) | The factory refuses that file to the Red stage, and only a person may lift that. The hook in `load_tests` runs the same tests without touching it |

No ADR: the change is inside one operator's script and adds no service, module or interface to the system. This
section holds the context, the options and the consequences.

## Threats

| Id | Threat | Control | Proof |
|---|---|---|---|
| T1 | A copy with personal data outlives the check and is read, backed up or moved with the volume | No dump file; one exit path; look before PASS; the next check cleans up | Scenarios 1 to 7 and 11 |
| T2 | `RESTORE_DB` carries SQL, or names a database that must live | Strict pattern, refused names, quoted identifier, before any change | Scenario 10 |
| T3 | A second check removes the first one's copy, or a crossed stop removes a running lock | The lock comes before any removal and is released last; `docker rm` of the lock without `-f` | Scenario 8 |
| T4 | The new containers widen access to the database | No image is pulled, no port, no volume of the installation; the lock has no network; the copy container has no added rights (`--cap-drop ALL`, `no-new-privileges`, user `postgres`) and no lasting volume (`--tmpfs` over the image's data directory); no password on a command line | `test_helper_containers_have_no_extra_rights` over the logged calls; D no new volume remains |
| T5 | An error text of `pg_restore` shows a row | As today, it goes only to the operator's terminal; the log stays in a folder only its user can read and is deleted at the end | `test_success_leaves_no_copy` and scenario 4 check that the folder is gone |
| T6 | A check of `infra-v1.1.1` runs at the same time; it knows no lock | It cannot be prevented from here. The guide says to use one version per machine | None: accepted risk |

Remaining risks:

- After a forced kill or a power cut the test database stays until the next check or until a person removes it. The
  guide says so.
- Deleting does not wipe disk blocks or the write-ahead log. This is out of scope.

## Write set

- `scripts/resilience-check.sh`
- `tests/test_resilience_copies.py`
- `tests/resilience_standin.py`
- `tests/resilience_docker.py`
- `tests/test_platform_cycle.py` (only `load_tests`)
- `.github/workflows/ci.yml`
- `docs/OPERATION.md`
- `.aisdlc/changes/backup-check-leaves-no-copy.md`

## Open questions

- [not blocking] Should `verify.sh` name `tests/test_resilience_copies.py` on a line of its own? Only a person can add it, and nothing here waits for it. Whoever adds it also takes the name out of `load_tests`, or the tests run twice.
- [not blocking] Docker could not be reached while planning. Three facts are from knowledge, not from a run: end of input reaches `cat` when the Docker client is killed; a container joined to the database's network is accepted on `127.0.0.1` without a password, as in the image's default `pg_hba.conf`; `pg_restore` reads this dump from a pipe. The Docker command checks all three. If the second fails, pass the password by environment, never on the command line.
- [not blocking] An installation that tightened `pg_hba.conf` for `127.0.0.1` but not for the local socket would now get a FAIL that names the refused login. None is known.
- [not blocking] `RESTORE_DB` can still name another real database on the same server, which would be dropped, as today. The intent asks only to protect the application's. The guide warns about it.
- [not blocking] The next version is assumed to be `infra-v1.1.2`. The Owner decides the name when tagging.
