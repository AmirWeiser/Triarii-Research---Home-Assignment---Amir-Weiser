"""Tables owned by the alert-manager service."""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Float, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from rfam.db import AlertBase


class AlertRow(AlertBase):
    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alerts_rule_state", "rule_id", "state"),)

    alert_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    rule_id: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))
    severity: Mapped[str] = mapped_column(String(16))
    frequency_mhz: Mapped[float] = mapped_column(Float)  # reference frequency of the signal
    sensor_ids: Mapped[list[str]] = mapped_column(ARRAY(String(64)))
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    occurrences: Mapped[int] = mapped_column(Integer)
    peak_power_dbm: Mapped[float] = mapped_column(Float)
    resolve_after_s: Mapped[float] = mapped_column(Float)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(16), nullable=True)  # auto | manual | expired
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AlertObservationRow(AlertBase):
    """Contributing observations (a reference plus a small snapshot, so no cross-service reads)."""

    __tablename__ = "alert_observations"

    alert_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    observation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    sensor_id: Mapped[str] = mapped_column(String(64))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    frequency_mhz: Mapped[float] = mapped_column(Float)
    power_dbm: Mapped[float] = mapped_column(Float)


class SignalTrackerRow(AlertBase):
    """Pending (not yet alerting) condition for one (rule, sensor, signal)."""

    __tablename__ = "signal_trackers"
    __table_args__ = (Index("ix_tracker_rule_sensor", "rule_id", "sensor_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    rule_id: Mapped[str] = mapped_column(String(64))
    sensor_id: Mapped[str] = mapped_column(String(64))
    frequency_mhz: Mapped[float] = mapped_column(Float)
    last_reset: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # list of {"id": obs_id, "ts": iso, "f": mhz, "p": dbm} for the current candidate run
    matches: Mapped[list[dict]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ProcessedEventRow(AlertBase):
    """Idempotency log: an event_id is applied at most once even if Redis redelivers it."""

    __tablename__ = "processed_events"

    event_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
