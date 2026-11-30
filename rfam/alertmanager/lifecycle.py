"""Alert lifecycle: threshold-duration tracking, deduplication, expiry and late-event policy.

All decisions use observation event time. Wall-clock time is used only for:
  * the lateness bound (events older than max_event_lateness_s are discarded), and
  * the periodic resolver (now - last_seen > resolve_after_s).

Persistence ("the condition must hold for min_duration_s") is evaluated per (rule, sensor, signal):
a run is a sequence of matches from one sensor with event-time gaps <= continuity_gap_s and no
"reset" (in-band, below-threshold observation) in between. An alert opens when the latest run
spans >= min_duration_s of event time. Message count is irrelevant.

Once open, an alert represents (rule, signal) across sensors: matches from any sensor whose
frequency is within signal_freq_tolerance_mhz of the alert's reference frequency update it.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from rfam.alertmanager.models import AlertObservationRow, AlertRow, ProcessedEventRow, SignalTrackerRow
from rfam.events import RfEvent

log = logging.getLogger("rfam.lifecycle")
ACTIVE_STATES = ("OPEN", "ACKNOWLEDGED")


@dataclass(frozen=True)
class LifecycleConfig:
    continuity_gap_s: float = 5.0
    signal_freq_tolerance_mhz: float = 0.5
    max_event_lateness_s: float = 120.0


def _nearest(rows, freq: float, tolerance: float):
    """Deterministic signal matching: closest reference frequency wins; ties -> oldest, then id."""
    candidates = [r for r in rows if abs(r.frequency_mhz - freq) <= tolerance]
    if not candidates:
        return None
    return min(candidates, key=lambda r: (abs(r.frequency_mhz - freq), _tiebreak(r)))


def _tiebreak(row):
    if isinstance(row, AlertRow):
        return (row.first_seen, row.alert_id)
    return (datetime.min.replace(tzinfo=UTC), str(row.id))


def _ts(m: dict) -> datetime:
    return datetime.fromisoformat(m["ts"])


def latest_run(matches: list[dict], gap_s: float) -> list[dict]:
    """Return the most recent contiguous run (event-time gaps <= gap_s) of sorted matches."""
    if not matches:
        return []
    ordered = sorted(matches, key=lambda m: (_ts(m), m["id"]))
    run = [ordered[-1]]
    for m in reversed(ordered[:-1]):
        if (_ts(run[0]) - _ts(m)).total_seconds() > gap_s:
            break
        run.insert(0, m)
    return run


def handle_event(session: Session, event: RfEvent, cfg: LifecycleConfig, now: datetime | None = None) -> str:
    """Apply one event inside the caller's transaction. Returns a short outcome label."""
    now = now or datetime.now(UTC)
    rule = event.rule

    # serialize all state changes for one rule (safe with several consumer replicas)
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": rule.rule_id})

    inserted = session.execute(
        pg_insert(ProcessedEventRow)
        .values(event_id=event.event_id)
        .on_conflict_do_nothing()
        .returning(ProcessedEventRow.event_id)
    ).first()
    if inserted is None:
        return "duplicate"

    if (now - event.timestamp).total_seconds() > cfg.max_event_lateness_s:
        return "too_late"

    if event.kind == "reset":
        return _apply_reset(session, event, cfg)
    return _apply_match(session, event, cfg, now)


def _apply_reset(session: Session, event: RfEvent, cfg: LifecycleConfig) -> str:
    """Below-threshold in-band observation: interrupts this sensor's pending runs at that frequency."""
    trackers = session.scalars(
        select(SignalTrackerRow)
        .where(SignalTrackerRow.rule_id == event.rule.rule_id, SignalTrackerRow.sensor_id == event.sensor_id)
        .with_for_update()
    ).all()
    hit = False
    for t in trackers:
        if abs(t.frequency_mhz - event.frequency_mhz) > cfg.signal_freq_tolerance_mhz:
            continue
        hit = True
        if t.last_reset is None or event.timestamp > t.last_reset:
            t.last_reset = event.timestamp
        # drop every match at or before the interruption; works for late resets too
        t.matches = [m for m in t.matches if _ts(m) > event.timestamp]
    return "reset" if hit else "reset_noop"


def _closed_episode_covers(session: Session, event: RfEvent, cfg: LifecycleConfig) -> bool:
    """True if a RESOLVED alert for this signal already covers the event's time (stale event)."""
    resolved = session.scalars(
        select(AlertRow).where(
            AlertRow.rule_id == event.rule.rule_id,
            AlertRow.state == "RESOLVED",
            AlertRow.frequency_mhz.between(
                event.frequency_mhz - cfg.signal_freq_tolerance_mhz,
                event.frequency_mhz + cfg.signal_freq_tolerance_mhz,
            ),
            AlertRow.resolved_at >= event.timestamp - timedelta(days=1),
        )
    ).all()
    ts = event.timestamp
    for a in resolved:
        if ts <= a.last_seen:
            return True
        if a.resolution == "manual":
            if a.resolved_at is not None and ts <= a.resolved_at:
                return True
        elif ts <= a.last_seen + timedelta(seconds=a.resolve_after_s):
            # had it arrived on time, it would have kept that alert alive
            return True
    return False


def _apply_match(session: Session, event: RfEvent, cfg: LifecycleConfig, now: datetime) -> str:
    rule = event.rule
    active_rows = session.scalars(
        select(AlertRow).where(AlertRow.rule_id == rule.rule_id, AlertRow.state.in_(ACTIVE_STATES)).with_for_update()
    ).all()
    alert = _nearest(active_rows, event.frequency_mhz, cfg.signal_freq_tolerance_mhz)

    if alert is not None:
        gap = (event.timestamp - alert.last_seen).total_seconds()
        if gap > alert.resolve_after_s:
            # the alert should already have expired in event time (resolver/consumer lag):
            # close it and treat this match as the start of a new episode
            alert.state, alert.resolution, alert.resolved_at = "RESOLVED", "expired", now
            session.flush()
        elif event.timestamp < alert.first_seen - timedelta(seconds=cfg.continuity_gap_s):
            return "stale"
        else:
            _update_alert(session, alert, event)
            return "updated"

    if _closed_episode_covers(session, event, cfg):
        return "stale"

    trackers = session.scalars(
        select(SignalTrackerRow)
        .where(SignalTrackerRow.rule_id == rule.rule_id, SignalTrackerRow.sensor_id == event.sensor_id)
        .with_for_update()
    ).all()
    tracker = _nearest(trackers, event.frequency_mhz, cfg.signal_freq_tolerance_mhz)
    if tracker is None:
        tracker = SignalTrackerRow(
            rule_id=rule.rule_id, sensor_id=event.sensor_id, frequency_mhz=event.frequency_mhz, matches=[]
        )
        session.add(tracker)
    elif tracker.last_reset is not None and event.timestamp <= tracker.last_reset:
        return "stale"  # before a known interruption; cannot belong to the current run

    entry = {
        "id": event.observation_id,
        "ts": event.timestamp.isoformat(),
        "f": event.frequency_mhz,
        "p": event.power_dbm,
    }
    matches = [m for m in tracker.matches if m["id"] != event.observation_id] + [entry]
    run = latest_run(matches, cfg.continuity_gap_s)
    tracker.matches = run  # older, disconnected matches can never contribute again

    duration = (_ts(run[-1]) - _ts(run[0])).total_seconds()
    if duration < rule.min_duration_s:
        return "pending"

    alert = _open_alert(session, event, run)
    session.delete(tracker)
    _absorb_other_sensor_trackers(session, alert, event, cfg)
    return "opened"


def _absorb_other_sensor_trackers(session: Session, alert: AlertRow, event: RfEvent, cfg: LifecycleConfig) -> None:
    """Fold other sensors' pending runs of the same signal into the newly opened alert."""
    others = session.scalars(
        select(SignalTrackerRow)
        .where(SignalTrackerRow.rule_id == alert.rule_id, SignalTrackerRow.sensor_id != event.sensor_id)
        .with_for_update()
    ).all()
    for t in others:
        if abs(t.frequency_mhz - alert.frequency_mhz) > cfg.signal_freq_tolerance_mhz:
            continue
        # only runs that are still current relative to the alert (not old, disconnected episodes)
        run = [m for m in t.matches if _ts(m) >= alert.first_seen - timedelta(seconds=cfg.continuity_gap_s)]
        for m in run:
            _update_alert(
                session,
                alert,
                RfEvent(
                    f"{m['id']}:{alert.rule_id}", "match", m["id"], t.sensor_id, _ts(m), m["f"], m["p"], event.rule
                ),
            )
        session.delete(t)


def _update_alert(session: Session, alert: AlertRow, event: RfEvent) -> None:
    added = session.execute(
        pg_insert(AlertObservationRow)
        .values(
            alert_id=alert.alert_id,
            observation_id=event.observation_id,
            sensor_id=event.sensor_id,
            timestamp=event.timestamp,
            frequency_mhz=event.frequency_mhz,
            power_dbm=event.power_dbm,
        )
        .on_conflict_do_nothing()
        .returning(AlertObservationRow.observation_id)
    ).first()
    if added is None:
        return
    alert.occurrences += 1
    alert.last_seen = max(alert.last_seen, event.timestamp)  # never moves backwards
    alert.peak_power_dbm = max(alert.peak_power_dbm, event.power_dbm)
    if event.sensor_id not in alert.sensor_ids:
        alert.sensor_ids = sorted([*alert.sensor_ids, event.sensor_id])
    alert.severity = event.rule.severity
    alert.resolve_after_s = event.rule.resolve_after_s


def _open_alert(session: Session, event: RfEvent, run: list[dict]) -> AlertRow:
    alert = AlertRow(
        alert_id=f"alrt-{uuid.uuid4().hex[:12]}",
        rule_id=event.rule.rule_id,
        state="OPEN",
        severity=event.rule.severity,
        frequency_mhz=run[0]["f"],
        sensor_ids=[event.sensor_id],
        first_seen=_ts(run[0]),
        last_seen=_ts(run[-1]),
        occurrences=len(run),
        peak_power_dbm=max(m["p"] for m in run),
        resolve_after_s=event.rule.resolve_after_s,
    )
    session.add(alert)
    session.flush()
    session.execute(
        pg_insert(AlertObservationRow)
        .values(
            [
                {
                    "alert_id": alert.alert_id,
                    "observation_id": m["id"],
                    "sensor_id": event.sensor_id,
                    "timestamp": _ts(m),
                    "frequency_mhz": m["f"],
                    "power_dbm": m["p"],
                }
                for m in run
            ]
        )
        .on_conflict_do_nothing()
    )
    log.info("alert opened %s rule=%s freq=%.3f", alert.alert_id, alert.rule_id, alert.frequency_mhz)
    return alert


def resolve_expired(session: Session, now: datetime | None = None) -> list[str]:
    """Periodic resolver: atomically resolve active alerts idle longer than resolve_after_s.

    The WHERE clause is re-checked under the row lock, so a concurrent consumer update that moves
    last_seen forward prevents the resolution.
    """
    now = now or datetime.now(UTC)
    result = session.execute(
        update(AlertRow)
        .where(
            AlertRow.state.in_(ACTIVE_STATES),
            text(
                "alerts.last_seen < CAST(:now AS timestamptz) - make_interval(secs => alerts.resolve_after_s)"
            ).bindparams(now=now),
        )
        .values(state="RESOLVED", resolution="auto", resolved_at=now)
        .returning(AlertRow.alert_id)
    )
    ids = [r[0] for r in result]
    session.commit()
    return ids


def gc_trackers(session: Session, older_than_s: float) -> int:
    result = session.execute(
        text("DELETE FROM signal_trackers WHERE updated_at < now() - make_interval(secs => :s)"),
        {"s": older_than_s},
    )
    # idempotency keys only need to outlive possible redeliveries (pending reclaim + lateness bound)
    session.execute(text("DELETE FROM processed_events WHERE processed_at < now() - interval '1 day'"))
    session.commit()
    return result.rowcount or 0
