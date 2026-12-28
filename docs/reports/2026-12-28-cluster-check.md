# Cluster check report — 2026-12-28

First real runs of `scripts/cluster_check.py` (Issue #2641, NOTA-22), by hand on one
workstation, before the pull request was merged. Every line below is copied from a
command output on that host. Nothing in this file is a target or an estimate.

## Tool versions

| Tool | Reported version |
|------|------------------|
| kind | v0.33.0 go1.27.1 darwin/arm64 |
| kubectl (client) | v1.36.1 |
| kustomize | v5.8.3 |
| Docker server | 29.10.2 |
| Trivy | 0.77.0 (CI pins 0.75.0) |

Images: `notaire-backend` and `notaire-frontend` built from Notaire `main` at
`e8ba95c86c529ea1889d22d9350fa6efe6708eb6` with
`docker build -f backend-api/Dockerfile .` and `docker build frontend`.
The database image is the one the manifests name, `postgres:16.15`.

## The check, with its default ten quiet minutes

Command: `BACKEND_IMAGE=… FRONTEND_IMAGE=… python3 scripts/cluster_check.py`,
no local change to the tree.

| Commit | Started (UTC) | Ended (UTC) | Result | Exit |
|--------|---------------|-------------|--------|------|
| `2ecae618417c0d2c9bbb13b043bc65009baa3faa` | 04:37:56 | 04:53:09 | `PASS quiet-minutes=10` | 0 |
| `b64932d20fa8ca9013f55d83f69374d47c5bbc5f` | 04:59:33 | 05:14:41 | `PASS quiet-minutes=10` | 0 |
| `c4e21c8535158e01b113be9f95cd2c794207ceeb` | 06:02:21 | 06:17:33 | `PASS quiet-minutes=10` | 0 |

Each run covers R1 (empty cluster, temporary storage), R2 (a lasting volume written
by `infra-v1.1.2`, then the hardened version, the database pod recreated, then the
undo) and R3 (a lasting volume written by the hardened version, then the undo).
After each run `kind get clusters` printed `No kind clusters found.`

In each of the three runs the check printed, once for R1, R2 and R3:

```
NOTE backend: restarted 1 time(s) before ready
```

The backend starts before the database accepts connections, exits
(`Connection to postgres:5432 refused`) and is started again by the cluster. No
restart was seen after the four services were ready.

Between `b64932d2` and `c4e21c85`, and between `c4e21c85` and the head of the pull
request at the time of this report (`a15f07d23826514c2081a6a0bde9f85fd19b9a53`),
only `docs/OPERATION.md` and `tests/_restrictions.py` changed
(`git diff --stat`): the manifests and the check are the ones that passed.

## The Undo section of the operation page, run word for word

At `a15f07d2`, from a standalone infrastructure clone, on a kind cluster where the
hardened release had written a lasting volume (the claim `postgres-data` that the
check itself adds for its lasting runs). The command blocks of `docs/OPERATION.md`,
section Undo, were run one by one as written; the block for the co-located root was
left out, as the page says. The only stand-in gave the previous release's backend
and frontend the two locally built images; nothing was done for the volume.

- Six blocks, each exit 0.
- Data folder under the hardened release, and after the undo:
  `/var/lib/postgresql/data/pgdata`.
- Volumes of the `postgres` Deployment after the undo:
  `[{"name":"postgres-data","persistentVolumeClaim":{"claimName":"postgres-data"}}]`.
- The previous release's pod has no security context (`{}`).
- Row count of 42 tables and 55 rows of migration history: unchanged.

The same section at `2154ae17` (before the claim was carried over) was run the same
way and ended with an empty database: the previous release's staging overlay keeps
the database on temporary storage, and applying it replaced the claim.

The co-located command of the page was tried read-only in a Notaire clone:
`git rev-parse --git-path modules/infra` printed `.git/modules/infra`, and
`git --git-dir=… archive infra-v1.1.2 deploy/kustomize` listed the manifests.

## Manifest scan

`trivy config --severity HIGH,CRITICAL --exit-code 1 deploy` at `c4e21c85`, Trivy
0.77.0: no HIGH and no CRITICAL finding, exit 0. The pull request's `manifest-scan`
job runs the same command with Trivy 0.75.0.

## Not run

- The production compose installation was not started for this change. Its compose
  file and `deploy/kustomize/base/nginx.conf` are unchanged.
- No run on Linux by hand: that is the `cluster` job of this repository's CI.
- The staging overlay keeps the database on temporary storage. There an update, an
  undo or a deleted database pod starts with an empty database; the operation page
  says so and asks for a verified copy first.
