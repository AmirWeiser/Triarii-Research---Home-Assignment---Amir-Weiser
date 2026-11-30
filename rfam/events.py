"""Event contract between ingestion (producer) and alert-manager (consumer).

One event is published per (observation, enabled rule) where the observation lies inside the
rule's band:
  kind="match"  power_dbm >  threshold_dbm  -> condition true
  kind="reset"  power_dbm <= threshold_dbm  -> condition false (breaks persistence)
The event carries a snapshot of the rule so the alert-manager never reads ingestion tables.
"""

import json
from dataclasses import asdict, dataclass
from datetime import datetime


@dataclass(frozen=True)
class RuleSnapshot:
    rule_id: str
    threshold_dbm: float
    min_duration_s: float
    resolve_after_s: float
    severity: str
    version: int


@dataclass(frozen=True)
class RfEvent:
    event_id: str  # "<observation_id>:<rule_id>" - idempotency key
    kind: str  # "match" | "reset"
    observation_id: int
    sensor_id: str
    timestamp: datetime
    frequency_mhz: float
    power_dbm: float
    rule: RuleSnapshot

    def to_fields(self) -> dict[str, str]:
        data = asdict(self)
        data["timestamp"] = self.timestamp.isoformat()
        return {"data": json.dumps(data)}

    @classmethod
    def from_fields(cls, fields: dict) -> "RfEvent":
        raw = fields.get("data") or fields.get(b"data")
        data = json.loads(raw)
        data["timestamp"] = datetime.fromisoformat(data["timestamp"])
        data["rule"] = RuleSnapshot(**data["rule"])
        return cls(**data)
