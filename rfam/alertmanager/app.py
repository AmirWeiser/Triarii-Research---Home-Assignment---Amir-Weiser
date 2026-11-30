"""Alert-manager service: consumes rule events, manages alert lifecycle, serves the alerts API."""

import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from sqlalchemy import any_, select
from sqlalchemy.orm import Session

from rfam.alertmanager.models import AlertObservationRow, AlertRow
from rfam.alertmanager.worker import Workers
from rfam.config import get_settings
from rfam.db import AlertBase, db_ping, get_engine, get_session
from rfam.schemas import AlertDetail, AlertOut, AlertState, ContributingObservation, Severity

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("rfam.alertmanager")
VERSION = os.getenv("GIT_SHA", "dev")
MANUAL_ACTIONS = Counter("rfam_alert_manual_actions_total", "Manual alert actions", ["action"])

workers: Workers | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global workers
    AlertBase.metadata.create_all(get_engine())
    if os.getenv("DISABLE_WORKERS") != "1":  # tests drive the workers explicitly
        workers = Workers(get_settings())
        workers.start()
    log.info("alert-manager started version=%s", VERSION)
    yield
    if workers:
        workers.shutdown()


app = FastAPI(title="RF Alert Manager Service", version=VERSION, lifespan=lifespan)


@app.get("/health")
def health() -> JSONResponse:
    db_ok = db_ping()
    worker_status = workers.healthy() if workers else {"consumer": False, "resolver": False}
    ok = db_ok and all(worker_status.values())
    body = {
        "service": "alert-manager",
        "status": "ok" if ok else "unhealthy",
        "version": VERSION,
        "database": "ok" if db_ok else "error",
        **{k: "ok" if v else "stalled" for k, v in worker_status.items()},
    }
    return JSONResponse(body, status_code=200 if ok else 503)


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def alert_out(a: AlertRow) -> AlertOut:
    return AlertOut(
        alert_id=a.alert_id,
        rule_id=a.rule_id,
        state=a.state,
        severity=a.severity,
        frequency_mhz=a.frequency_mhz,
        sensor_ids=a.sensor_ids,
        first_seen=a.first_seen,
        last_seen=a.last_seen,
        occurrences=a.occurrences,
        peak_power_dbm=a.peak_power_dbm,
        acknowledged_at=a.acknowledged_at,
        resolved_at=a.resolved_at,
        resolution=a.resolution,
    )


@app.get("/api/v1/alerts", response_model=list[AlertOut])
def list_alerts(
    state: AlertState | None = None,
    severity: Severity | None = None,
    sensor_id: str | None = None,
    rule_id: str | None = None,
    min_freq_mhz: float | None = None,
    max_freq_mhz: float | None = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
) -> list[AlertOut]:
    stmt = select(AlertRow)
    if state:
        stmt = stmt.where(AlertRow.state == state)
    if severity:
        stmt = stmt.where(AlertRow.severity == severity)
    if sensor_id:
        stmt = stmt.where(any_(AlertRow.sensor_ids) == sensor_id)
    if rule_id:
        stmt = stmt.where(AlertRow.rule_id == rule_id)
    if min_freq_mhz is not None:
        stmt = stmt.where(AlertRow.frequency_mhz >= min_freq_mhz)
    if max_freq_mhz is not None:
        stmt = stmt.where(AlertRow.frequency_mhz <= max_freq_mhz)
    stmt = stmt.order_by(AlertRow.last_seen.desc(), AlertRow.alert_id).limit(limit).offset(offset)
    return [alert_out(a) for a in session.scalars(stmt)]


@app.get("/api/v1/alerts/{alert_id}", response_model=AlertDetail)
def get_alert(alert_id: str, session: Session = Depends(get_session)) -> AlertDetail:
    alert = session.get(AlertRow, alert_id)
    if alert is None:
        raise HTTPException(404, detail=f"alert {alert_id!r} not found")
    obs = session.scalars(
        select(AlertObservationRow)
        .where(AlertObservationRow.alert_id == alert_id)
        .order_by(AlertObservationRow.timestamp, AlertObservationRow.observation_id)
    )
    return AlertDetail(
        **alert_out(alert).model_dump(),
        contributing_observations=[
            ContributingObservation(
                observation_id=o.observation_id,
                sensor_id=o.sensor_id,
                timestamp=o.timestamp,
                frequency_mhz=o.frequency_mhz,
                power_dbm=o.power_dbm,
            )
            for o in obs
        ],
    )


def _locked_alert(session: Session, alert_id: str) -> AlertRow:
    alert = session.get(AlertRow, alert_id, with_for_update=True)
    if alert is None:
        raise HTTPException(404, detail=f"alert {alert_id!r} not found")
    return alert


@app.post("/api/v1/alerts/{alert_id}/ack", response_model=AlertOut)
def ack_alert(alert_id: str, session: Session = Depends(get_session)) -> AlertOut:
    alert = _locked_alert(session, alert_id)
    if alert.state == "RESOLVED":
        raise HTTPException(409, detail="alert is already RESOLVED")
    if alert.state == "OPEN":  # acknowledging twice is a no-op
        alert.state = "ACKNOWLEDGED"
        alert.acknowledged_at = datetime.now(UTC)
        MANUAL_ACTIONS.labels("ack").inc()
    session.commit()
    return alert_out(alert)


@app.post("/api/v1/alerts/{alert_id}/resolve", response_model=AlertOut)
def resolve_alert(alert_id: str, session: Session = Depends(get_session)) -> AlertOut:
    alert = _locked_alert(session, alert_id)
    if alert.state == "RESOLVED":
        raise HTTPException(409, detail="alert is already RESOLVED")
    alert.state, alert.resolution, alert.resolved_at = "RESOLVED", "manual", datetime.now(UTC)
    MANUAL_ACTIONS.labels("resolve").inc()
    session.commit()
    return alert_out(alert)
