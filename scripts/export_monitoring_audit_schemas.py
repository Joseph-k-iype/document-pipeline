"""Export standalone monitoring/audit contracts without optional integrations."""

import json
from pathlib import Path

from monitoring_audit import AuditContext, AuditRecord, MonitoringAuditConfig


def main():
    destination = Path(__file__).resolve().parents[1] / "schemas" / "monitoring-audit"
    destination.mkdir(parents=True, exist_ok=True)
    for contract in (AuditContext, AuditRecord, MonitoringAuditConfig):
        (destination / f"{contract.__name__}.json").write_text(
            json.dumps(contract.model_json_schema(), indent=2) + "\n"
        )


if __name__ == "__main__":
    main()
