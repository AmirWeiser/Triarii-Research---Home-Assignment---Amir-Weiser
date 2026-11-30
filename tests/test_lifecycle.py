"""Alert lifecycle tests: drive handle_event / resolve_expired directly with controlled event time."""

import itertools
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from rfam.alertmanager.lifecycle import LifecycleConfig, handle_event, resolve_expired
from rfam.alertmanager.models import AlertObservationRow, AlertRow, SignalTrackerRow
from rfam.events import RfEvent, RuleSnapshot

T0 = datetime(2026, 10, 6, 10, 0, 0, tzinfo=UTC)
CFG = LifecycleConfig(continuity_gap_s=5, signal_freq_tolerance_mhz=0.5, max_event_lateness_s=3600)
RULE = RuleSnapshot("rule-ism", threshold_dbm=-50, min_duration_s=10, resolve_after_s=60, severity="HIGH", version=1)
_ids = itertools.count(1)


def ev(t: float, kind="match", sensor="s1", freq=2437.0, power=-40.0, obs_id=None, rule=RULE) -> RfEvent:
    oid = obs_id or next(_ids)
    return RfEvent(f"{oid}:{rule.rule_id}", kind, oid, sensor, T0 + timedelta(seconds=t), freq, power, rule)


def feed(session, events, now_offset=None):
    outcomes = []
    for e in events:
        now = T0 + timedelta(seconds=now_offset) if now_offset is not None else e.timestamp + timedelta(seconds=1)
        outcomes.append(handle_event(session, e, CFG, now=now))
        session.commit()
    return outcomes


def alerts(session, state=None):
    stmt = select(AlertRow).order_by(AlertRow.first_seen)
    if state:
        stmt = stmt.where(AlertRow.state == state)
    return session.scalars(stmt).all()


def test_short_burst_does_not_open_alert(session):
    feed(session, [ev(t) for t in range(0, 4)])  # 3 s of event time
    assert alerts(session) == []


def test_message_count_is_not_duration(session):
    # 200 matches within 2 seconds of event time: many messages, short duration
    feed(session, [ev(i / 100) for i in range(200)])
    assert alerts(session) == []


def test_persistent_emitter_opens_alert_with_event_time(session):
    out = feed(session, [ev(t) for t in range(0, 11)])  # 0..10 s
    assert out[-1] == "opened" and out.count("opened") == 1
    [a] = alerts(session)
    assert a.state == "OPEN"
    assert a.first_seen == T0 and a.last_seen == T0 + timedelta(seconds=10)
    assert a.occurrences == 11 and a.peak_power_dbm == -40.0
    n_obs = len(session.scalars(select(AlertObservationRow).where(AlertObservationRow.alert_id == a.alert_id)).all())
    assert n_obs == 11


def test_interrupted_condition_is_not_continuous(session):
    # matches 0..5, signal drops below threshold at 6 (reset), matches again 7..12
    feed(session, [ev(t) for t in range(0, 6)] + [ev(6, kind="reset", power=-70)] + [ev(t) for t in range(7, 13)])
    assert alerts(session) == []  # 0..12 would be 12 s, but the run only started at 7
    feed(session, [ev(t) for t in range(13, 18)])  # 7..17 = 10 s
    [a] = alerts(session)
    assert a.first_seen == T0 + timedelta(seconds=7)


def test_late_reset_still_breaks_persistence(session):
    feed(session, [ev(t) for t in range(0, 9)])  # 0..8, pending
    feed(session, [ev(4.5, kind="reset", power=-70)])  # arrives late, interruption at 4.5
    feed(session, [ev(t) for t in range(9, 14)])  # 5..13 = 8 s -> still pending
    assert alerts(session) == []
    feed(session, [ev(t) for t in range(14, 16)])  # 5..15 = 10 s
    [a] = alerts(session)
    assert a.first_seen == T0 + timedelta(seconds=5)


def test_gap_larger_than_continuity_breaks_run(session):
    feed(session, [ev(t) for t in range(0, 6)] + [ev(t) for t in range(12, 20)])  # 6 s gap
    assert alerts(session) == []


def test_reset_from_other_sensor_does_not_break_run(session):
    feed(session, [ev(t) for t in range(0, 6)] + [ev(5.5, kind="reset", sensor="s2", power=-70)])
    feed(session, [ev(t) for t in range(6, 11)])
    assert len(alerts(session)) == 1


def test_deduplication_updates_existing_alert(session):
    feed(session, [ev(t) for t in range(0, 11)])
    feed(session, [ev(11, power=-30), ev(12, sensor="s2", freq=2437.2), ev(13)])
    [a] = alerts(session)
    assert a.occurrences == 14
    assert a.peak_power_dbm == -30
    assert a.sensor_ids == ["s1", "s2"]
    assert a.last_seen == T0 + timedelta(seconds=13)


def test_other_sensors_pending_matches_are_folded_into_new_alert(session):
    events = []
    for t in range(0, 11):
        events += [ev(t, sensor="s1"), ev(t + 0.5, sensor="s2", freq=2437.1, power=-30)]
    feed(session, events)
    [a] = alerts(session)
    assert a.sensor_ids == ["s1", "s2"]
    assert a.occurrences == 22 and a.peak_power_dbm == -30
    assert session.scalars(select(SignalTrackerRow)).all() == []


def test_far_frequency_is_a_different_signal(session):
    feed(session, [ev(t) for t in range(0, 11)])
    feed(session, [ev(t, freq=2450.0) for t in range(0, 11)])
    assert sorted(a.frequency_mhz for a in alerts(session)) == [2437.0, 2450.0]


def test_nearest_alert_wins_deterministically(session):
    feed(session, [ev(t, freq=2437.0) for t in range(0, 11)])
    feed(session, [ev(t, freq=2437.8) for t in range(0, 11)])  # 0.8 apart -> two alerts
    feed(session, [ev(11, freq=2437.5, power=-20)])  # 0.5 from 2437.0, 0.3 from 2437.8
    by_freq = {a.frequency_mhz: a for a in alerts(session)}
    assert by_freq[2437.8].peak_power_dbm == -20
    assert by_freq[2437.0].peak_power_dbm == -40


def test_acknowledged_alert_keeps_updating(session):
    feed(session, [ev(t) for t in range(0, 11)])
    [a] = alerts(session)
    a.state = "ACKNOWLEDGED"
    session.commit()
    feed(session, [ev(11), ev(12)])
    [a] = alerts(session)
    assert a.state == "ACKNOWLEDGED" and a.occurrences == 13


def test_auto_resolve_then_new_alert(session):
    feed(session, [ev(t) for t in range(0, 11)])
    assert resolve_expired(session, now=T0 + timedelta(seconds=69)) == []  # 59 s idle
    resolved = resolve_expired(session, now=T0 + timedelta(seconds=71))  # 61 s idle
    assert len(resolved) == 1
    [a] = alerts(session)
    assert a.state == "RESOLVED" and a.resolution == "auto"
    # emitter comes back after the resolved episode -> new alert after min_duration
    feed(session, [ev(t) for t in range(100, 111)])
    states = [a.state for a in alerts(session)]
    assert states == ["RESOLVED", "OPEN"]


def test_late_event_never_moves_last_seen_backwards(session):
    feed(session, [ev(t) for t in range(0, 21)])
    feed(session, [ev(15.5, power=-35)], now_offset=22)
    [a] = alerts(session)
    assert a.last_seen == T0 + timedelta(seconds=20)
    assert a.occurrences == 22 and a.peak_power_dbm == -35


def test_stale_event_after_resolution_does_not_reopen(session):
    feed(session, [ev(t) for t in range(0, 11)])
    resolve_expired(session, now=T0 + timedelta(seconds=80))
    # delayed observations from inside the old episode (before last_seen + resolve_after_s)
    out = feed(session, [ev(t) for t in range(20, 40)], now_offset=85)
    assert set(out) == {"stale"}
    assert len(alerts(session)) == 1
    assert session.scalars(select(SignalTrackerRow)).all() == []


def test_too_late_events_are_dropped():
    from rfam.db import session_factory

    cfg = LifecycleConfig(continuity_gap_s=5, signal_freq_tolerance_mhz=0.5, max_event_lateness_s=120)
    with session_factory()() as s:
        out = handle_event(s, ev(0), cfg, now=T0 + timedelta(seconds=121))
        s.commit()
        assert out == "too_late"
        assert s.scalars(select(SignalTrackerRow)).all() == []


def test_duplicate_delivery_is_idempotent(session):
    events = [ev(t) for t in range(0, 11)]
    feed(session, events)
    out = feed(session, events + [events[-1]])
    assert set(out) == {"duplicate"}
    [a] = alerts(session)
    assert a.occurrences == 11


def test_match_after_event_time_expiry_starts_new_episode(session):
    # resolver lagged: the alert is still OPEN although 61 s of event time passed without a match
    feed(session, [ev(t) for t in range(0, 11)])
    out = feed(session, [ev(71)])
    assert out == ["pending"]
    old = alerts(session)[0]
    assert old.state == "RESOLVED" and old.resolution == "expired"
    assert old.last_seen == T0 + timedelta(seconds=10)
    feed(session, [ev(t) for t in range(72, 82)])
    assert [a.state for a in alerts(session)] == ["RESOLVED", "OPEN"]
