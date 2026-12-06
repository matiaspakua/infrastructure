# SLOs and SLIs

The numbers below are the thresholds already encoded in the alert rules and in
the k6 script. They are not measurements. Measured results live in
`docs/reports/` after a run, and only there.

Source for the load-test objectives: Notaire CU74 (issues #594 and #1047).
The k6 thresholds are `p(95)<2000` and `rate<0.01`. CU74 also states an
absolute response budget under 10 seconds, and a product target of under
300 MB of RAM per process and under 50% CPU. Those last two are not alert
rules. A report may compare a measurement to them; this page does not claim
they were met.

| SLI | Objective | Page or fail | Signal |
|-----|-----------|--------------|--------|
| API latency | p95 ≤ 2s | `HighApiLatency` after 10 minutes above 2s; k6 fails the run above 2s | `http_server_requests_seconds_bucket`, k6 `http_req_duration` |
| Load-test errors | failed request rate < 1% (`rate<0.01`) | k6 threshold | `http_req_failed` |
| API 5xx ratio | ≤ 5% over 5 minutes | `HighHttp5xxRatio` | `http_server_requests_seconds_count` |
| Backend scrape | `up == 1` | `BackendDown` after 1 minute | `up{job="notaire-backend"}` |
| Any scrape target | `up == 1` | `TargetDown` after 2 minutes | `up` |
| Blackbox probe | `probe_success == 1` | `ServiceDown` after 2 minutes | `probe_success` |
| JVM heap | ≤ 85% of max for 5 minutes | `HighJvmHeapUsage` | `jvm_memory_used_bytes` / `jvm_memory_max_bytes` |
| PostgreSQL connections | ≤ 80% of `max_connections` for 5 minutes | `HighDatabaseConnections` | `pg_stat_database_numbackends` |
| Hikari pool | ≤ 90% of max for 5 minutes | `ConnectionPoolSaturated` | `hikaricp_connections_active` |
| Host memory available | ≥ 10% for 10 minutes | `HostMemoryLow` | `node_memory_MemAvailable_bytes` |
| Host disk free | ≥ 10% on large ext4/xfs/btrfs mounts for 10 minutes | `HostDiskLow` | `node_filesystem_avail_bytes` |
| Login failures | ≤ 50% of login attempts for 2 minutes | `HighLoginFailureRate` | `notaire_operation_total{operation="login"}` |
| Bad-credential rate | ≤ 0.5 per second for 1 minute | `SuspiciousLoginActivity` | `notaire_operation_total{status="bad_credentials"}` |
| Lockouts | no `locked` login outcome for 1 minute | `LoginLockoutSpike` | `notaire_operation_total{status="locked"}` |

Each alert has a response in [ALERT-RUNBOOKS](ALERT-RUNBOOKS.md). There is no
on-call rota; escalation stays in [INCIDENT-RUNBOOK](INCIDENT-RUNBOOK.md).

The 5xx page (5%) is looser than the k6 error budget (1%). A run can pass k6
and still be inside the page threshold. Do not treat them as one number.
