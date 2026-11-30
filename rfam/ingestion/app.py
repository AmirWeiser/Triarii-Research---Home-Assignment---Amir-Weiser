"""Ingestion service: observations, sensors, rules, rule evaluation and event publishing."""

import logging
import os
from collections import Counter as PyCounter
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import redis
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import ValidationError
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from rfam.config import get_settings
from rfam.db import IngestionBase, db_ping, get_engine, get_session, session_factory
from rfam.events import RfEvent, RuleSnapshot
from rfam.ingestion.models import ObservationRow, RuleRow, SensorRow
from rfam.ingestion.rules_loader import seed_rules_from_file
from rfam.schemas import (
    Location,
    ObservationIn,
    ObservationOut,
    Rule,
    RuleBody,
    RuleUpdate,
    SensorOut,
    check_not_in_future,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("rfam.ingestion")
VERSION = os.getenv("GIT_SHA", "dev")

OBS_ACCEPTED = Counter("rfam_ingest_observations_accepted_total", "Observations persisted")
OBS_REJECTED = Counter("rfam_ingest_requests_rejected_total", "Ingest requests rejected by validation")
EVENTS_PUBLISHED = Counter("rfam_ingest_events_published_total", "Events published to Redis", ["kind"])
PUBLISH_FAILURES = Counter("rfam_ingest_publish_failures_total", "Failed event publications")

_redis: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _redis
    if _redis is None:
        _redis = redis.Redis.from_url(get_settings().redis_url, socket_timeout=5)
    return _redis


@asynccontextmanager
async def lifespan(app: FastAPI):
    IngestionBase.metadata.create_all(get_engine())
    with session_factory()() as session:
        seeded = seed_rules_from_file(session, get_settings().rules_file)
    log.info("ingestion started version=%s seeded_rules=%s", VERSION, seeded)
    yield


app = FastAPI(title="RF Ingestion Service", version=VERSION, lifespan=lifespan)


# ---------------------------------------------------------------- health / metrics
@app.get("/health")
def health() -> JSONResponse:
    db_ok = db_ping()
    try:
        redis_ok = bool(get_redis().ping())
    except Exception:
        redis_ok = False
    ok = db_ok and redis_ok
    body = {
        "service": "ingestion",
        "status": "ok" if ok else "unhealthy",
        "version": VERSION,
        "database": "ok" if db_ok else "error",
        "redis": "ok" if redis_ok else "error",
    }
    return JSONResponse(body, status_code=200 if ok else 503)


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ---------------------------------------------------------------- observations
def _validate_batch(payload: Any) -> list[ObservationIn]:
    """Atomic batch validation: any invalid item rejects the whole request."""
    settings = get_settings()
    items = payload if isinstance(payload, list) else [payload]
    if isinstance(payload, list) and not payload:
        raise HTTPException(422, detail="batch must contain at least one observation")
    if len(items) > settings.max_batch_size:
        raise HTTPException(413, detail=f"batch larger than {settings.max_batch_size} observations")
    valid, errors = [], []
    for index, item in enumerate(items):
        try:
            obs = ObservationIn.model_validate(item)
            check_not_in_future(obs.timestamp, settings.max_future_skew_s)
            valid.append(obs)
        except ValidationError as exc:
            for err in exc.errors(include_url=False, include_context=False, include_input=False):
                errors.append({"index": index, "field": ".".join(map(str, err["loc"])), "error": err["msg"]})
        except ValueError as exc:
            errors.append({"index": index, "field": "timestamp", "error": str(exc)})
    if errors:
        OBS_REJECTED.inc()
        raise HTTPException(
            422,
            detail={
                "message": f"{len({e['index'] for e in errors})} of {len(items)} observation(s) invalid; "
                "batch rejected, nothing was stored",
                "errors": errors,
            },
        )
    return valid


def build_events(rows: list[ObservationRow], rules: list[RuleRow]) -> list[RfEvent]:
    events = []
    for row in rows:
        for rule in rules:
            if not (rule.band_min_mhz <= row.frequency_mhz <= rule.band_max_mhz):
                continue
            events.append(
                RfEvent(
                    event_id=f"{row.id}:{rule.rule_id}",
                    kind="match" if row.power_dbm > rule.threshold_dbm else "reset",
                    observation_id=row.id,
                    sensor_id=row.sensor_id,
                    timestamp=row.timestamp,
                    frequency_mhz=row.frequency_mhz,
                    power_dbm=row.power_dbm,
                    rule=RuleSnapshot(
                        rule_id=rule.rule_id,
                        threshold_dbm=rule.threshold_dbm,
                        min_duration_s=rule.min_duration_s,
                        resolve_after_s=rule.resolve_after_s,
                        severity=rule.severity,
                        version=rule.version,
                    ),
                )
            )
    return events


def _upsert_sensors(session: Session, observations: list[ObservationIn]) -> None:
    latest: dict[str, ObservationIn] = {}
    counts = PyCounter(o.sensor_id for o in observations)
    for o in observations:
        if o.sensor_id not in latest or o.timestamp > latest[o.sensor_id].timestamp:
            latest[o.sensor_id] = o
    for sensor_id in sorted(latest):  # sorted -> consistent lock order across concurrent requests
        o = latest[sensor_id]
        stmt = pg_insert(SensorRow).values(
            sensor_id=sensor_id,
            last_seen=o.timestamp,
            last_lat=o.location.lat,
            last_lon=o.location.lon,
            observation_count=counts[sensor_id],
        )
        newer = stmt.excluded.last_seen > SensorRow.last_seen
        stmt = stmt.on_conflict_do_update(
            index_elements=[SensorRow.sensor_id],
            set_={
                # out-of-order data never moves last_seen backwards
                "last_seen": func.greatest(SensorRow.last_seen, stmt.excluded.last_seen),
                "last_lat": case((newer, stmt.excluded.last_lat), else_=SensorRow.last_lat),
                "last_lon": case((newer, stmt.excluded.last_lon), else_=SensorRow.last_lon),
                "observation_count": SensorRow.observation_count + stmt.excluded.observation_count,
            },
        )
        session.execute(stmt)


@app.post("/api/v1/observations", status_code=201)
async def ingest(request: Request, session: Session = Depends(get_session)) -> dict:
    try:
        payload = await request.json()
    except Exception:
        OBS_REJECTED.inc()
        raise HTTPException(400, detail="request body must be valid JSON") from None
    observations = _validate_batch(payload)

    rows = [
        ObservationRow(
            sensor_id=o.sensor_id,
            timestamp=o.timestamp,
            frequency_mhz=o.frequency_mhz,
            bandwidth_khz=o.bandwidth_khz,
            power_dbm=o.power_dbm,
            lat=o.location.lat,
            lon=o.location.lon,
        )
        for o in observations
    ]
    session.add_all(rows)
    _upsert_sensors(session, observations)
    session.flush()  # assigns ids
    rules = list(session.scalars(select(RuleRow).where(RuleRow.enabled.is_(True))))
    events = build_events(rows, rules)
    session.commit()
    OBS_ACCEPTED.inc(len(rows))

    # NOTE: publication happens after the DB commit. A crash between the two loses events;
    # see DECISIONS.md (transactional outbox is the production fix).
    try:
        if events:
            settings = get_settings()
            pipe = get_redis().pipeline(transaction=False)
            for event in events:
                pipe.xadd(settings.stream_name, event.to_fields(), maxlen=settings.stream_maxlen, approximate=True)
            pipe.execute()
        for event in events:
            EVENTS_PUBLISHED.labels(event.kind).inc()
    except redis.RedisError:
        PUBLISH_FAILURES.inc()
        log.exception("event publication failed for %d events", len(events))
        raise HTTPException(
            503, detail="observations were stored but rule events could not be published; do not retry"
        ) from None

    return {
        "accepted": len(rows),
        "observation_ids": [r.id for r in rows],
        "events_published": len(events),
        "matches": sum(1 for e in events if e.kind == "match"),
    }


def _obs_out(r: ObservationRow) -> ObservationOut:
    return ObservationOut(
        id=r.id,
        sensor_id=r.sensor_id,
        timestamp=r.timestamp,
        frequency_mhz=r.frequency_mhz,
        bandwidth_khz=r.bandwidth_khz,
        power_dbm=r.power_dbm,
        location=Location(lat=r.lat, lon=r.lon),
        received_at=r.received_at,
    )


@app.get("/api/v1/observations", response_model=list[ObservationOut])
def query_observations(
    sensor_id: str | None = None,
    min_freq_mhz: float | None = None,
    max_freq_mhz: float | None = None,
    start: datetime | None = Query(None, description="inclusive, ISO-8601"),
    end: datetime | None = Query(None, description="inclusive, ISO-8601"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
) -> list[ObservationOut]:
    stmt = select(ObservationRow)
    if sensor_id:
        stmt = stmt.where(ObservationRow.sensor_id == sensor_id)
    if min_freq_mhz is not None:
        stmt = stmt.where(ObservationRow.frequency_mhz >= min_freq_mhz)
    if max_freq_mhz is not None:
        stmt = stmt.where(ObservationRow.frequency_mhz <= max_freq_mhz)
    if start is not None:
        stmt = stmt.where(ObservationRow.timestamp >= start)
    if end is not None:
        stmt = stmt.where(ObservationRow.timestamp <= end)
    stmt = stmt.order_by(ObservationRow.timestamp.desc(), ObservationRow.id.desc()).limit(limit).offset(offset)
    return [_obs_out(r) for r in session.scalars(stmt)]


@app.get("/api/v1/sensors", response_model=list[SensorOut])
def list_sensors(session: Session = Depends(get_session)) -> list[SensorOut]:
    rows = session.scalars(select(SensorRow).order_by(SensorRow.sensor_id))
    return [
        SensorOut(
            sensor_id=r.sensor_id,
            last_seen=r.last_seen,
            last_location=Location(lat=r.last_lat, lon=r.last_lon),
            observation_count=r.observation_count,
        )
        for r in rows
    ]


# ---------------------------------------------------------------- rules
def rule_out(r: RuleRow) -> Rule:
    return Rule(
        rule_id=r.rule_id,
        name=r.name,
        type=r.type,
        band={"min_mhz": r.band_min_mhz, "max_mhz": r.band_max_mhz},
        threshold_dbm=r.threshold_dbm,
        min_duration_s=r.min_duration_s,
        resolve_after_s=r.resolve_after_s,
        severity=r.severity,
        enabled=r.enabled,
    )


def apply_rule(row: RuleRow, body: RuleBody) -> None:
    row.name = body.name
    row.type = body.type
    row.band_min_mhz = body.band.min_mhz
    row.band_max_mhz = body.band.max_mhz
    row.threshold_dbm = body.threshold_dbm
    row.min_duration_s = body.min_duration_s
    row.resolve_after_s = body.resolve_after_s
    row.severity = body.severity
    row.enabled = body.enabled


@app.get("/api/v1/rules", response_model=list[Rule])
def list_rules(session: Session = Depends(get_session)) -> list[Rule]:
    return [rule_out(r) for r in session.scalars(select(RuleRow).order_by(RuleRow.rule_id))]


@app.get("/api/v1/rules/{rule_id}", response_model=Rule)
def get_rule(rule_id: str, session: Session = Depends(get_session)) -> Rule:
    row = session.get(RuleRow, rule_id)
    if row is None:
        raise HTTPException(404, detail=f"rule {rule_id!r} not found")
    return rule_out(row)


@app.post("/api/v1/rules", response_model=Rule, status_code=201)
def create_rule(rule: Rule, session: Session = Depends(get_session)) -> Rule:
    if session.get(RuleRow, rule.rule_id) is not None:
        raise HTTPException(409, detail=f"rule {rule.rule_id!r} already exists")
    row = RuleRow(rule_id=rule.rule_id, version=1)
    apply_rule(row, rule)
    session.add(row)
    session.commit()
    return rule_out(row)


@app.put("/api/v1/rules/{rule_id}", response_model=Rule)
def update_rule(rule_id: str, update: RuleUpdate, session: Session = Depends(get_session)) -> Rule:
    row = session.get(RuleRow, rule_id, with_for_update=True)
    if row is None:
        raise HTTPException(404, detail=f"rule {rule_id!r} not found")
    merged = rule_out(row).model_dump(exclude={"rule_id"}) | update.model_dump(exclude_unset=True)
    try:
        body = RuleBody.model_validate(merged)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_url=False, include_context=False)) from None
    apply_rule(row, body)
    row.version += 1
    session.commit()
    return rule_out(row)


@app.delete("/api/v1/rules/{rule_id}", status_code=204)
def delete_rule(rule_id: str, session: Session = Depends(get_session)) -> Response:
    row = session.get(RuleRow, rule_id)
    if row is None:
        raise HTTPException(404, detail=f"rule {rule_id!r} not found")
    session.delete(row)
    session.commit()
    return Response(status_code=204)
