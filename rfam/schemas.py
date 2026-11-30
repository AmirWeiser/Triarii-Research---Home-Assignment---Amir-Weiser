"""Pydantic API models and validation rules."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$"
Severity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
AlertState = Literal["OPEN", "ACKNOWLEDGED", "RESOLVED"]


def parse_utc_timestamp(value: object) -> datetime:
    """Accept only ISO-8601 strings with an explicit UTC offset ('Z' or '+00:00')."""
    if not isinstance(value, str):
        raise ValueError("timestamp must be an ISO-8601 string, e.g. 2026-10-06T10:15:30Z")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"timestamp is not valid ISO-8601: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a UTC designator ('Z' or '+00:00')")
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be in UTC ('Z' or '+00:00')")
    return parsed.astimezone(UTC)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Location(StrictModel):
    lat: float = Field(strict=True, ge=-90, le=90, allow_inf_nan=False)
    lon: float = Field(strict=True, ge=-180, le=180, allow_inf_nan=False)


class ObservationIn(StrictModel):
    sensor_id: str = Field(strict=True, pattern=ID_PATTERN)
    timestamp: datetime
    frequency_mhz: float = Field(strict=True, ge=1, le=6000, allow_inf_nan=False)
    bandwidth_khz: float = Field(strict=True, gt=0, allow_inf_nan=False)
    power_dbm: float = Field(strict=True, ge=-150, le=30, allow_inf_nan=False)
    location: Location

    @field_validator("timestamp", mode="before")
    @classmethod
    def _utc(cls, v: object) -> datetime:
        return parse_utc_timestamp(v)


def check_not_in_future(ts: datetime, max_skew_s: float) -> None:
    if ts > datetime.now(UTC) + timedelta(seconds=max_skew_s):
        raise ValueError(f"timestamp is more than {max_skew_s:.0f}s in the future")


class ObservationOut(BaseModel):
    id: int
    sensor_id: str
    timestamp: datetime
    frequency_mhz: float
    bandwidth_khz: float
    power_dbm: float
    location: Location
    received_at: datetime


class SensorOut(BaseModel):
    sensor_id: str
    last_seen: datetime
    last_location: Location
    observation_count: int


class Band(StrictModel):
    min_mhz: float = Field(strict=True, ge=1, le=6000, allow_inf_nan=False)
    max_mhz: float = Field(strict=True, ge=1, le=6000, allow_inf_nan=False)

    @model_validator(mode="after")
    def _ordered(self) -> "Band":
        if self.min_mhz >= self.max_mhz:
            raise ValueError("band.min_mhz must be lower than band.max_mhz")
        return self


class RuleBody(StrictModel):
    name: str = Field(min_length=1, max_length=200)
    type: Literal["power_threshold"] = "power_threshold"
    band: Band
    threshold_dbm: float = Field(strict=True, ge=-150, le=30, allow_inf_nan=False)
    min_duration_s: float = Field(strict=True, ge=0, le=86400)
    resolve_after_s: float = Field(strict=True, gt=0, le=86400)
    severity: Severity
    enabled: bool = True


class Rule(RuleBody):
    rule_id: str = Field(pattern=ID_PATTERN)


class RuleUpdate(StrictModel):
    """PUT body: any subset of rule fields (e.g. {"enabled": false})."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    type: Literal["power_threshold"] | None = None
    band: Band | None = None
    threshold_dbm: float | None = Field(default=None, strict=True, ge=-150, le=30, allow_inf_nan=False)
    min_duration_s: float | None = Field(default=None, strict=True, ge=0, le=86400)
    resolve_after_s: float | None = Field(default=None, strict=True, gt=0, le=86400)
    severity: Severity | None = None
    enabled: bool | None = None


class AlertOut(BaseModel):
    alert_id: str
    rule_id: str
    state: AlertState
    severity: str
    frequency_mhz: float
    sensor_ids: list[str]
    first_seen: datetime
    last_seen: datetime
    occurrences: int
    peak_power_dbm: float
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    resolution: str | None = None


class ContributingObservation(BaseModel):
    observation_id: int
    sensor_id: str
    timestamp: datetime
    frequency_mhz: float
    power_dbm: float


class AlertDetail(AlertOut):
    contributing_observations: list[ContributingObservation]
