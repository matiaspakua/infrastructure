#!/usr/bin/env python3
"""Guards infrastructure#7. check-infra.sh must use the actuator credential from the env file.

Prometheus no longer uses admin/admin (#1657). A health check that still
sends that pair reports a false 401, and a failed check must not exit 0.
"""

from __future__ import annotations

import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-infra.sh"


class CheckInfraCredentialsTest(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")

    def test_metrics_probe_does_not_hardcode_admin_admin(self):
        self.assertNotIn("admin:admin", self.text)
        self.assertIn("ACTUATOR_USER", self.text)
        self.assertIn("ACTUATOR_PASSWORD", self.text)

    def test_failed_checks_exit_nonzero(self):
        failure = self.text.index("service(s) not responding")
        exit_call = self.text.index("exit 1", failure)
        self.assertLess(failure, exit_call)

    def test_start_infra_warns_when_it_rotates_under_a_running_api(self):
        start = (SCRIPT.parent / "start-infra.sh").read_text(encoding="utf-8")
        self.assertIn("Generated a random ACTUATOR_PASSWORD", start)
        self.assertIn("notary-backend", start)


if __name__ == "__main__":
    unittest.main()
