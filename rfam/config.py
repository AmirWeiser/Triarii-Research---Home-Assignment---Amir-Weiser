"""Environment-based configuration shared by both services."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False)

    database_url: str = "postgresql+psycopg://rfam@127.0.0.1:5432/rfam"  # always set via DATABASE_URL
    redis_url: str = "redis://127.0.0.1:6379/0"
    stream_name: str = "rf.matches"
    stream_maxlen: int = 100_000  # approximate cap so Redis memory stays bounded

    # ingestion
    rules_file: str = "config/rules.yaml"
    max_batch_size: int = 1000
    max_future_skew_s: float = 300.0  # reject timestamps further than this in the future

    # alert-manager
    consumer_group: str = "alert-manager"
    consumer_name: str = "alert-manager-1"
    continuity_gap_s: float = 5.0  # max event-time gap between matches that still counts as "continuous"
    signal_freq_tolerance_mhz: float = 0.5  # matches within this distance belong to the same signal
    max_event_lateness_s: float = 120.0  # events older than this (vs. wall clock) are discarded
    resolver_interval_s: float = 2.0
    pending_idle_ms: int = 60_000  # reclaim messages pending longer than this (crashed consumer)
    tracker_ttl_s: float = 3600.0  # garbage-collect stale pending trackers


@lru_cache
def get_settings() -> Settings:
    return Settings()
