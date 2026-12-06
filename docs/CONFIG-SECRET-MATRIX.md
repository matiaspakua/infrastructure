# Config and secret matrix

Nothing in this table is a real secret. Local placeholders live in
`.env.example` and in the Notaire root `.env.example`. Production and
Kubernetes must replace every one of them. Do not commit `.env`.

Prometheus does not store the actuator password. Compose mounts
`ACTUATOR_USER` and `ACTUATOR_PASSWORD` as files, and `prometheus.yml` reads
`username_file` and `password_file`.

| Name | Local compose | Cloud compose | Prod compose | Kubernetes `notaire-secrets` | Notes |
|------|---------------|---------------|--------------|------------------------------|-------|
| `POSTGRES_DB` | `.env`, default `notaire` | same | `${POSTGRES_DB:?}` | `POSTGRES_DB` | |
| `POSTGRES_USER` | `.env`, default `admin` | same | `${POSTGRES_USER:?}` | `POSTGRES_USER` | Also the JDBC user |
| `POSTGRES_PASSWORD` | `.env` | same | `${POSTGRES_PASSWORD:?}` | `POSTGRES_PASSWORD` | |
| `SPRING_DATASOURCE_URL` | composed as `jdbc:postgresql://postgres:5432/...` | `jdbc:postgresql://127.0.0.1:5432/...` | `jdbc:postgresql://postgres:5432/...` | key in the Secret | |
| `JWT_SECRET` | `.env`, at least 32 bytes | same | `${JWT_SECRET:?}` | `JWT_SECRET` | Example value is rejected by the API |
| `NOTAIRE_MFA_ENCRYPTION_KEY` | `ensure-mfa-encryption-key.sh` when empty | same | `${NOTAIRE_MFA_ENCRYPTION_KEY:?}` | `NOTAIRE_MFA_ENCRYPTION_KEY` | `openssl rand -base64 32` |
| `NOTAIRE_MFA_POLICY` | `OPTIONAL` | same | `OPTIONAL` unless set | literal `OPTIONAL` on the Deployment | Not a secret |
| `ACTUATOR_USER` | `.env` (`notaire-metrics`) | same | `${ACTUATOR_USER:?}` | `ACTUATOR_USER` | Scrape identity |
| `ACTUATOR_PASSWORD` | `ensure-actuator-credentials.sh` replaces `change-me` | same | `${ACTUATOR_PASSWORD:?}`, 16+ characters, not `admin` | `ACTUATOR_PASSWORD` | ProductionCredentialsGuard refuses weak values when `ENVIRONMENT=production` |
| `APP_ADMIN_USER` | `.env` | same | `${APP_ADMIN_USER:?}` | `APP_ADMIN_USER` | Seeded admin |
| `APP_ADMIN_PASSWORD` | `.env` | same | `${APP_ADMIN_PASSWORD:?}` | `APP_ADMIN_PASSWORD` | Seed skipped outside development when the value is blank or `admin` |
| `POSTGRES_EXPORTER_USER` | `.env` | same | Flyway placeholder, not a backend env key | `POSTGRES_EXPORTER_USER` | Role from Flyway V12, `pg_monitor` only |
| `POSTGRES_EXPORTER_PASSWORD` | `.env` | same | Flyway placeholder | `POSTGRES_EXPORTER_PASSWORD` | |
| `PGADMIN_DEFAULT_EMAIL` | `.env` | same | absent (no pgAdmin) | absent | Dev and cloud only |
| `PGADMIN_DEFAULT_PASSWORD` | `.env` | same | absent | absent | Dev and cloud only |
| `GRAFANA_ADMIN_USER` | infra `.env` | same | not on the API | absent | Local Grafana is anonymous Admin on loopback |
| `GRAFANA_ADMIN_PASSWORD` | infra `.env` | same | not on the API | absent | |
| `SONAR_DB_USER` | infra `.env` | same | not in prod compose | absent | SonarQube's own database |
| `SONAR_DB_PASSWORD` | infra `.env` | same | not in prod compose | absent | |
| `SONAR_ADMIN_USER` | infra `.env` | same | not in prod compose | absent | |
| `SONAR_ADMIN_PASSWORD` | infra `.env` | same | not in prod compose | absent | `run-sonar.sh` rotates the first login |
| `SONAR_TOKEN` | written by `run-sonar.sh` | same | absent | absent | Stay empty in git |
| `COOKIE_SECURE` | `false` in dev `.env` | same | default `true` | literal `true` | |
| `ENVIRONMENT` | `development` | `development` (cloud file does not change it) | `production` | `production` | |
| `SPRING_FLYWAY_BASELINE_ON_MIGRATE` | `true` | `true` | `false` | `false` | |
| `OTEL_METRICS_URL` | default `http://devsecops-otel-collector:4318/v1/metrics` | set `http://127.0.0.1:4318/v1/metrics` | not set on prod compose | not in the overlay | #2544 |
| `OTEL_TRACES_URL` | default `http://devsecops-otel-collector:4318/v1/traces` | set `http://127.0.0.1:4318/v1/traces` | not set | not in the overlay | #2544 |
| `APP_NETWORK` | `notaire_notary-network` | created by name when `INFRA_CLOUD=1` | `notary-network` inside the prod project | cluster DNS | |
| Image tag | `0.12.0` | `0.12.0` | `0.12.0` | overlay `newTag: 0.12.0` | Notaire release v0.12.0 |

`start.sh` reads the Notaire root `.env`. `start-infra.sh` reads
`$INFRA_ENV_FILE`, then `infra/.env`, then that same root `.env`.
