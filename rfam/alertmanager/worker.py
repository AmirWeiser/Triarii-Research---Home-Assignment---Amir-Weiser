"""Background workers of the alert-manager: Redis Streams consumer and periodic resolver."""

import logging
import threading
import time
from datetime import UTC, datetime

import redis
from prometheus_client import Counter, Gauge
from sqlalchemy import func, select

from rfam.alertmanager.lifecycle import (
    ACTIVE_STATES,
    LifecycleConfig,
    gc_trackers,
    handle_event,
    resolve_expired,
)
from rfam.alertmanager.models import AlertRow
from rfam.config import Settings
from rfam.db import session_factory
from rfam.events import RfEvent

log = logging.getLogger("rfam.worker")

EVENTS = Counter("rfam_alert_events_processed_total", "Events processed by outcome", ["outcome"])
EVENT_ERRORS = Counter("rfam_alert_event_errors_total", "Events that failed processing (will be retried)")
ALERTS_RESOLVED = Counter("rfam_alert_alerts_auto_resolved_total", "Alerts resolved by the periodic resolver")
ACTIVE_ALERTS = Gauge("rfam_alert_active_alerts", "Alerts in OPEN or ACKNOWLEDGED state")
STREAM_LAG = Gauge("rfam_alert_consumer_pending_messages", "Messages delivered but not yet acknowledged")


def lifecycle_config(s: Settings) -> LifecycleConfig:
    return LifecycleConfig(
        continuity_gap_s=s.continuity_gap_s,
        signal_freq_tolerance_mhz=s.signal_freq_tolerance_mhz,
        max_event_lateness_s=s.max_event_lateness_s,
    )


class Workers:
    def __init__(self, settings: Settings):
        self.s = settings
        self.cfg = lifecycle_config(settings)
        self.redis = redis.Redis.from_url(settings.redis_url, socket_timeout=10)
        self.stop = threading.Event()
        self.consumer_heartbeat = 0.0
        self.resolver_heartbeat = 0.0
        self.threads: list[threading.Thread] = []

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        for target, name in ((self._consume_loop, "consumer"), (self._resolve_loop, "resolver")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self.threads.append(t)

    def shutdown(self) -> None:
        self.stop.set()
        for t in self.threads:
            t.join(timeout=5)

    def healthy(self, max_age_s: float = 30.0) -> dict[str, bool]:
        now = time.monotonic()
        return {
            "consumer": now - self.consumer_heartbeat < max_age_s,
            "resolver": now - self.resolver_heartbeat < max_age_s,
        }

    # ------------------------------------------------------------ consumer
    def ensure_group(self) -> None:
        try:
            self.redis.xgroup_create(self.s.stream_name, self.s.consumer_group, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def process(self, msg_id, fields) -> None:
        try:
            event = RfEvent.from_fields(fields)
        except Exception:
            # poison message: park it in a dead-letter stream and ack so it does not block the group
            log.exception("undecodable message %s moved to DLQ", msg_id)
            self.redis.xadd(self.s.stream_name + ".dlq", {k: v for k, v in fields.items()}, maxlen=10_000)
            self.redis.xack(self.s.stream_name, self.s.consumer_group, msg_id)
            EVENTS.labels("poison").inc()
            return
        try:
            with session_factory()() as session:
                outcome = handle_event(session, event, self.cfg)
                session.commit()
        except Exception:
            # not acked -> stays pending and is retried via XAUTOCLAIM (idempotent thanks to processed_events)
            EVENT_ERRORS.inc()
            log.exception("failed to process event %s", event.event_id)
            return
        self.redis.xack(self.s.stream_name, self.s.consumer_group, msg_id)
        EVENTS.labels(outcome).inc()

    def reclaim_pending(self) -> int:
        """Take over messages a crashed consumer received but never acknowledged."""
        claimed = self.redis.xautoclaim(
            self.s.stream_name,
            self.s.consumer_group,
            self.s.consumer_name,
            min_idle_time=self.s.pending_idle_ms,
            start_id="0-0",
            count=100,
        )
        messages = claimed[1]
        for msg_id, fields in messages:
            if fields:  # deleted (trimmed) entries come back empty
                self.process(msg_id, fields)
            else:
                self.redis.xack(self.s.stream_name, self.s.consumer_group, msg_id)
        return len(messages)

    def poll_once(self, block_ms: int = 2000) -> int:
        resp = self.redis.xreadgroup(
            self.s.consumer_group, self.s.consumer_name, {self.s.stream_name: ">"}, count=100, block=block_ms
        )
        n = 0
        for _stream, messages in resp or []:
            for msg_id, fields in messages:
                self.process(msg_id, fields)
                n += 1
        return n

    def _consume_loop(self) -> None:
        last_reclaim = 0.0
        while not self.stop.is_set():
            try:
                self.ensure_group()
                while not self.stop.is_set():
                    self.consumer_heartbeat = time.monotonic()
                    if time.monotonic() - last_reclaim > 15:
                        self.reclaim_pending()
                        STREAM_LAG.set(self.redis.xpending(self.s.stream_name, self.s.consumer_group)["pending"])
                        last_reclaim = time.monotonic()
                    self.poll_once()
            except Exception:
                log.exception("consumer loop error; retrying in 2s")
                self.stop.wait(2)

    # ------------------------------------------------------------ resolver
    def resolve_once(self) -> list[str]:
        with session_factory()() as session:
            resolved = resolve_expired(session, datetime.now(UTC))
            ACTIVE_ALERTS.set(
                session.scalar(select(func.count()).select_from(AlertRow).where(AlertRow.state.in_(ACTIVE_STATES)))
            )
        if resolved:
            ALERTS_RESOLVED.inc(len(resolved))
            log.info("auto-resolved %s", resolved)
        return resolved

    def _resolve_loop(self) -> None:
        last_gc = 0.0
        while not self.stop.is_set():
            try:
                self.resolver_heartbeat = time.monotonic()
                self.resolve_once()
                if time.monotonic() - last_gc > 300:
                    with session_factory()() as session:
                        gc_trackers(session, self.s.tracker_ttl_s)
                    last_gc = time.monotonic()
            except Exception:
                log.exception("resolver error")
            self.stop.wait(self.s.resolver_interval_s)
