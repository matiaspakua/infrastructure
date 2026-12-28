#!/usr/bin/env bash
# Verifies this infrastructure product (standalone or as a git submodule).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

python3 tests/test_check_infra_credentials.py
python3 tests/test_system_descriptor.py
python3 tests/test_infra_standalone.py
python3 tests/test_infra_prometheus_hardening.py
python3 tests/test_staging_kustomize.py
python3 tests/test_prod_auth_config.py
python3 tests/test_ingress_actuator.py
python3 tests/test_performance_test_assets.py
python3 tests/test_prod_compose.py
python3 tests/test_dev_stack_isolation.py
python3 tests/test_sonar_analysis.py
python3 tests/test_grafana_status_dashboards.py
python3 tests/test_postgres_exporter_english.py
python3 tests/test_otel_metrics_pipeline.py
python3 tests/test_log_trace_correlation.py
python3 tests/test_tempo_traces.py
python3 tests/test_alertmanager.py
python3 tests/test_homer_hub.py
python3 tests/test_infra_dashboards.py
python3 tests/test_obs_dashboard_wiring.py
python3 tests/test_local_tools_no_login.py
python3 tests/test_verify_signals.py
python3 tests/test_platform_cycle.py
python3 tests/test_gate_tmpdir.py
python3 tests/test_resilience_copies.py
python3 tests/test_incident_runbook.py
python3 tests/resilience_docker.py
