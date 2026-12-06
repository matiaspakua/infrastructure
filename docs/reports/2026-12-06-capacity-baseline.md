# Capacity baseline — 2026-12-06

Source is the k6 `summary.json` files and the Prometheus instant queries
recorded in [2026-12-06-infra-validation.md](2026-12-06-infra-validation.md).
The host Docker daemon reported container memory against **15.63GiB**.
No CPU sample was taken during the k6 run. The `docker stats` table in the
validation report is an after-load sample.

## Profiles

Both profiles use the CU74 thresholds already in `performance/k6/load-test.js`:
`http_req_duration` `p(95)<2000` and `http_req_failed` `rate<0.01`.
The absolute CU74 budget stated in the use case is under 10 seconds.
k6 v1.6.1. `BASE_URL=http://127.0.0.1:8080`. Endpoints: login in `setup`,
then `GET /api/v1/managements`, `/api/v1/budgets`, `/api/v1/procedures`.

| | smoke (`K6_PROFILE=smoke`) | load (`K6_PROFILE=load`, default) |
|--|----------------------------|-------------------------------------|
| Shape | 15s to 1 VU, 30s at 1 VU, 15s to 0 | 30s to 10 VU, 1m at 10 VU, 30s to 0 |
| Exit | 0 | 0 |
| Iterations | 57 | 901 |
| HTTP requests | 172 | 2704 |
| Failed-request rate | 0 | 0 |
| Checks failed | 0 of 172 | 0 of 2704 |
| p95 ms | 28.113886199999992 | 11.3294094 |
| max ms | 450.554807 | 261.862124 |
| Threshold p95 < 2000 | ok | ok |
| Threshold error rate < 0.01 | ok | ok |

The load p95 (11.3294094 ms) and the smoke p95 (28.113886199999992 ms) are
both under 2000 ms. The load max (261.862124 ms) and the smoke max
(450.554807 ms) are both under 10 seconds.

## Server-side latency in the same window

Prometheus, 5-minute rate, after the load run:

`histogram_quantile(0.95, sum(rate(http_server_requests_seconds_bucket{application="notaire-backend"}[5m])) by (le))`
= **0.015279046139660817** seconds (15.279 ms).

That is the API histogram, not the k6 client timer. Both are under 2 seconds.
Request rate over that window: **9.941617558292283** per second.
The 5xx ratio query returned no series. `pg_stat_database_numbackends` for
`notaire` was **7**. No alert was firing (`api/v1/alerts`: 0 firing).

## What this host does not justify

Replica counts on the production overlay stay at the base value of 1.
This run is one VM, one API container, ten virtual users, two minutes.
It does not measure a second replica, a node failure, or CPU at peak.
The API container's after-load RSS was **674.1MiB** of a **1GiB** limit.
CU74's written 300 MB per process is above that sample; see the validation
report. SonarQube was **2.092GiB** of 15.63GiB in the same sample, which is
the largest container and is not part of the request path under test.
