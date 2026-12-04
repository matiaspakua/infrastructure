"""Resolve product root vs adopter checkout for guard tests."""

from __future__ import annotations

import os
from pathlib import Path

TESTS = Path(__file__).resolve().parent
INFRA = TESTS.parent
_PARENT = INFRA.parent
_configured_root = os.environ.get("NOTAIRE_APP_ROOT")
APP_ROOT = Path(_configured_root) if _configured_root else (
    _PARENT if (_PARENT / "ops" / "system.yaml").is_file() else None
)
# REPO_ROOT remains for older guards; new adopter-aware guards use APP_ROOT.
REPO_ROOT = APP_ROOT or INFRA
ADOPTER_CHECKOUT = APP_ROOT is not None
