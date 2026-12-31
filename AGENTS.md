# Notaire infrastructure: guide for agents

This repository holds the Compose stacks, the observability stack, the Kubernetes manifests and the load test. [`MODULE.md`](MODULE.md) says what others may rely on and what this one reads from outside. The product and its full rules are in [notaire](https://github.com/matiaspakua/notaire/blob/main/AGENTS.md).

## Where things are

- `deploy/`: Compose and Kustomize
- `observability/`: Prometheus, Grafana, Loki and their dashboards
- `performance/`: the k6 load test
- `systems/`: what each system is
- `tests/`: the guards of all the above; a new one is also named in `verify.sh`

## How to work

1. Start from an issue, on a branch from an updated `main`.
2. Write the test that fails first, then the change.
3. Run `bash verify.sh`. A change is ready when it passes.
4. Update `MODULE.md` when what others rely on changes.
5. Use Conventional Commits. The product pins this repository by commit, so say in the pull request what it must update.

## Rules

- Put no application code here.
- Never write a credential in a file: it goes in the git-ignored `.env`.
- Keep every local port bound to `127.0.0.1`.
