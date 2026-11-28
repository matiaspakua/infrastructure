#!/usr/bin/env python3
"""Validate SYSTEM_DESCRIPTOR and write generated env + summary for the stack."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "systems" / "schema.json"
DEFAULT_FIXTURE = ROOT / "systems" / "fixtures" / "example.yaml"
GENERATED = ROOT / "observability" / "generated"


def _load_yaml(path: Path) -> dict:
    if yaml is None:
        raise SystemExit(
            "PyYAML is required to render a system descriptor. "
            "Install with: pip install pyyaml"
        )
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: descriptor must be a mapping")
    return data


def _validate(data: dict) -> list[str]:
    errors: list[str] = []
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    for key in schema.get("required", []):
        if key not in data:
            errors.append(f"missing top-level key: {key}")
    system = data.get("system") or {}
    if not isinstance(system, dict) or "id" not in system or "display_name" not in system:
        errors.append("system.id and system.display_name are required")
    network = data.get("network") or {}
    if not isinstance(network, dict) or not network.get("external_name"):
        errors.append("network.external_name is required")
    scrape = data.get("scrape")
    if not isinstance(scrape, list) or not scrape:
        errors.append("scrape must be a non-empty list")
    else:
        for i, job in enumerate(scrape):
            if not isinstance(job, dict) or not all(k in job for k in ("job", "target", "path")):
                errors.append(f"scrape[{i}] needs job, target, path")
    otel = data.get("otel") or {}
    if not isinstance(otel, dict) or not otel.get("endpoint"):
        errors.append("otel.endpoint is required")
    attrs = (otel.get("resource_attributes") or {}) if isinstance(otel, dict) else {}
    if not isinstance(attrs, dict) or not attrs.get("service.namespace"):
        errors.append("otel.resource_attributes.service.namespace is required")
    return errors


def resolve_descriptor() -> Path:
    env = os.environ.get("SYSTEM_DESCRIPTOR", "").strip()
    if env:
        path = Path(env).expanduser().resolve()
        if not path.is_file():
            raise SystemExit(f"SYSTEM_DESCRIPTOR not found: {path}")
        return path
    sibling = (ROOT.parent / "ops" / "system.yaml").resolve()
    if sibling.is_file():
        return sibling
    return DEFAULT_FIXTURE.resolve()


def main() -> int:
    descriptor = resolve_descriptor()
    data = _load_yaml(descriptor)
    errors = _validate(data)
    if errors:
        print("system descriptor invalid:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    GENERATED.mkdir(parents=True, exist_ok=True)
    network = data["network"]["external_name"]
    system_id = data["system"]["id"]
    env_path = GENERATED / "system.env"
    env_path.write_text(
        "\n".join(
            [
                f"APP_NETWORK={network}",
                f"SYSTEM_ID={system_id}",
                f"SYSTEM_DISPLAY_NAME={data['system']['display_name']}",
                f"OTEL_EXPORTER_OTLP_ENDPOINT={data['otel']['endpoint']}",
                f"SYSTEM_DESCRIPTOR={descriptor}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    summary = {
        "descriptor": str(descriptor),
        "system": data["system"],
        "network": data["network"],
        "scrape": data["scrape"],
        "otel": data["otel"],
        "dashboards": data.get("dashboards"),
        "probes": data.get("probes") or [],
    }
    (GENERATED / "system-summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"rendered system '{system_id}' from {descriptor}")
    print(f"  env: {env_path}")
    print(f"  summary: {GENERATED / 'system-summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
