# Notaire Kustomize manifests (issue #901)

KISS staging/production Kubernetes target mirroring
[`docker-compose.prod.yml`](../../docker-compose.prod.yml) (#1044):

| Service | Role | Service type |
|---------|------|--------------|
| `postgres` | Database | ClusterIP |
| `backend` | Spring Boot API | ClusterIP |
| `frontend` | Next.js UI | ClusterIP |
| `reverse-proxy` | Sole ingress (nginx) | LoadBalancer |

No pgAdmin. Secrets are placeholders only. CD (`.github/workflows/cd.yml`)
remains **publish-only** — apply these manifests manually to a real cluster.

Each of the four services runs as a user that is not root (postgres 999,
backend 1000, frontend 1001, reverse-proxy 101), on a read-only file system,
with no privilege escalation, no capabilities and the default system call
filter. Writable places: postgres `/var/lib/postgresql/data` and
`/var/run/postgresql`; backend `/tmp`; reverse-proxy `/tmp`; frontend none.
The update, the copy to take first, and the undo are on `docs/OPERATION.md`.

## Layout

```text
deploy/kustomize/
  base/                 # shared resources
  overlays/staging/     # GHCR 0.12.0 tags + environment=staging
  overlays/prod/        # GHCR 0.12.0 tags + environment=production
```

A pod restart loses the database (#2489). This installation must not hold an office's data.

## Quick start

```bash
# Requires kustomize v5+
kustomize build deploy/kustomize/overlays/staging
kustomize build deploy/kustomize/overlays/prod
bash scripts/validate-manifests.sh

# Static AC guard (issue #901)
python3 tests/test_staging_kustomize.py

# Apply (after creating the real Secret; leave the placeholder Secret out)
# See docs/OPERATION.md.
```

See `docs/200-architecture/209-deployment/README.md` for Secret keys, image
pinning, and the relationship to production compose.
