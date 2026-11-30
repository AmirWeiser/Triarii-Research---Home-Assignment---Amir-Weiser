"""API tests and an end-to-end flow: ingestion HTTP -> Postgres -> Redis Stream -> alert-manager -> alerts API."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from rfam.alertmanager import app as am_module
from rfam.alertmanager.worker import Workers
from rfam.config import get_settings
from rfam.ingestion import app as ing_module


@pytest.fixture
def ingestion():
    with TestClient(ing_module.app) as c:
        yield c


@pytest.fixture
def alerts_api():
    with TestClient(am_module.app) as c:
        yield c


def obs(t: datetime, sensor="sensor-01", freq=2437.0, power=-40.0):
    return {
        "sensor_id": sensor,
        "timestamp": t.isoformat().replace("+00:00", "Z"),
        "frequency_mhz": freq,
        "bandwidth_khz": 20000,
        "power_dbm": power,
        "location": {"lat": 32.08, "lon": 34.78},
    }


def test_health_reports_database(ingestion):
    body = ingestion.get("/health").json()
    assert body["database"] == "ok" and body["redis"] == "ok"


def test_single_and_batch_ingest_and_query(ingestion):
    now = datetime.now(UTC).replace(microsecond=0)
    assert ingestion.post("/api/v1/observations", json=obs(now)).status_code == 201
    batch = [obs(now - timedelta(seconds=i), sensor="sensor-02", freq=100.0) for i in range(1, 4)]
    r = ingestion.post("/api/v1/observations", json=batch)
    assert r.status_code == 201 and r.json()["accepted"] == 3

    assert len(ingestion.get("/api/v1/observations", params={"sensor_id": "sensor-02"}).json()) == 3
    assert len(ingestion.get("/api/v1/observations", params={"min_freq_mhz": 2000}).json()) == 1
    r = ingestion.get("/api/v1/observations", params={"start": (now - timedelta(seconds=2)).isoformat()})
    assert len(r.json()) == 3

    sensors = {s["sensor_id"]: s for s in ingestion.get("/api/v1/sensors").json()}
    assert sensors["sensor-02"]["last_seen"].startswith((now - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S"))
    assert sensors["sensor-02"]["observation_count"] == 3


def test_batch_is_atomic(ingestion):
    now = datetime.now(UTC)
    bad = obs(now)
    bad["power_dbm"] = 99
    r = ingestion.post("/api/v1/observations", json=[obs(now), bad])
    assert r.status_code == 422
    assert r.json()["detail"]["errors"][0]["index"] == 1
    assert ingestion.get("/api/v1/observations").json() == []


def test_future_timestamp_rejected(ingestion):
    r = ingestion.post("/api/v1/observations", json=obs(datetime.now(UTC) + timedelta(hours=1)))
    assert r.status_code == 422


def test_rules_crud_and_seeding_is_idempotent(ingestion):
    ids = [r["rule_id"] for r in ingestion.get("/api/v1/rules").json()]
    assert "rule-ism-high-power" in ids  # seeded from config/rules.yaml

    rule = {
        "rule_id": "rule-test",
        "name": "t",
        "type": "power_threshold",
        "band": {"min_mhz": 900, "max_mhz": 930},
        "threshold_dbm": -60,
        "min_duration_s": 5,
        "resolve_after_s": 30,
        "severity": "LOW",
    }
    assert ingestion.post("/api/v1/rules", json=rule).status_code == 201
    assert ingestion.post("/api/v1/rules", json=rule).status_code == 409
    r = ingestion.put("/api/v1/rules/rule-test", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert ingestion.put("/api/v1/rules/rule-test", json={"band": {"min_mhz": 950, "max_mhz": 940}}).status_code == 422

    # API edits/deletes survive a restart (re-seeding)
    assert ingestion.put("/api/v1/rules/rule-ism-high-power", json={"threshold_dbm": -55}).status_code == 200
    assert ingestion.delete("/api/v1/rules/rule-gnss-l1-interference").status_code == 204
    with TestClient(ing_module.app) as restarted:
        rules = {r["rule_id"]: r for r in restarted.get("/api/v1/rules").json()}
    assert rules["rule-ism-high-power"]["threshold_dbm"] == -55
    assert "rule-gnss-l1-interference" not in rules
    assert ingestion.delete("/api/v1/rules/rule-test").status_code == 204
    assert ingestion.delete("/api/v1/rules/rule-test").status_code == 404


def test_end_to_end_alert_flow(ingestion, alerts_api):
    workers = Workers(get_settings())
    workers.ensure_group()
    start = datetime.now(UTC) - timedelta(seconds=40)

    # short burst (3 s) at 2460 MHz and a persistent emitter (12 s) at 2437 MHz
    burst = [obs(start + timedelta(seconds=i), sensor="sensor-02", freq=2460.0) for i in range(4)]
    persistent = [obs(start + timedelta(seconds=i)) for i in range(13)]
    background = [obs(start + timedelta(seconds=i), sensor="sensor-03", freq=2437.0, power=-90) for i in range(3)]
    for batch in (burst, persistent, background):
        assert ingestion.post("/api/v1/observations", json=batch).status_code == 201

    processed = 0
    while (n := workers.poll_once(block_ms=200)) > 0:
        processed += n
    assert processed == 4 + 13 + 3  # all in-band events delivered and acked
    assert workers.redis.xpending(get_settings().stream_name, get_settings().consumer_group)["pending"] == 0

    [alert] = alerts_api.get("/api/v1/alerts", params={"state": "OPEN"}).json()
    assert alert["frequency_mhz"] == 2437.0 and alert["occurrences"] == 13
    assert alerts_api.get("/api/v1/alerts", params={"sensor_id": "sensor-02"}).json() == []
    assert len(alerts_api.get("/api/v1/alerts", params={"min_freq_mhz": 2430, "max_freq_mhz": 2440}).json()) == 1

    detail = alerts_api.get(f"/api/v1/alerts/{alert['alert_id']}").json()
    assert len(detail["contributing_observations"]) == 13

    assert alerts_api.post(f"/api/v1/alerts/{alert['alert_id']}/ack").json()["state"] == "ACKNOWLEDGED"
    resolved = alerts_api.post(f"/api/v1/alerts/{alert['alert_id']}/resolve").json()
    assert resolved["state"] == "RESOLVED" and resolved["resolution"] == "manual"
    assert alerts_api.post(f"/api/v1/alerts/{alert['alert_id']}/ack").status_code == 409
    assert alerts_api.get("/api/v1/alerts/nope").status_code == 404
