"""Tables owned by the ingestion service."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from rfam.db import IngestionBase


class ObservationRow(IngestionBase):
    __tablename__ = "observations"
    __table_args__ = (
        Index("ix_obs_sensor_ts", "sensor_id", "timestamp"),
        Index("ix_obs_ts", "timestamp"),
        Index("ix_obs_freq", "frequency_mhz"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sensor_id: Mapped[str] = mapped_column(String(64))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    frequency_mhz: Mapped[float] = mapped_column(Float)
    bandwidth_khz: Mapped[float] = mapped_column(Float)
    power_dbm: Mapped[float] = mapped_column(Float)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SensorRow(IngestionBase):
    __tablename__ = "sensors"

    sensor_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_lat: Mapped[float] = mapped_column(Float)
    last_lon: Mapped[float] = mapped_column(Float)
    observation_count: Mapped[int] = mapped_column(BigInteger, default=0)


class RuleRow(IngestionBase):
    __tablename__ = "rules"

    rule_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(32))
    band_min_mhz: Mapped[float] = mapped_column(Float)
    band_max_mhz: Mapped[float] = mapped_column(Float)
    threshold_dbm: Mapped[float] = mapped_column(Float)
    min_duration_s: Mapped[float] = mapped_column(Float)
    resolve_after_s: Mapped[float] = mapped_column(Float)
    severity: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RuleSeedLog(IngestionBase):
    """Remembers which config-file rules were already seeded, so restarts never resurrect
    rules deleted via the API or overwrite API edits."""

    __tablename__ = "rule_seed_log"

    rule_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    seeded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
