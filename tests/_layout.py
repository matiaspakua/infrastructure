"""Resolve product root vs adopter checkout for guard tests."""

from __future__ import annotations

from pathlib import Path

TESTS = Path(__file__).resolve().parent
INFRA = TESTS.parent
_PARENT = INFRA.parent
REPO_ROOT = (
    _PARENT
    if (_PARENT / "docker-compose.yml").exists()
    or (_PARENT / "docker-compose.prod.yml").exists()
    else INFRA
)
ADOPTER_CHECKOUT = REPO_ROOT != INFRA
