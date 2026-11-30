"""Tests run against real PostgreSQL and Redis (docker compose locally, service containers in CI).

TEST_DATABASE_URL / TEST_REDIS_URL point at a dedicated test database / Redis DB index so a
running dev stack is not affected.
"""

import os

os.environ.setdefault("TEST_DATABASE_URL", "postgresql+psycopg://rfam:rfam@127.0.0.1:5432/rfam_test")
os.environ.setdefault("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
os.environ["REDIS_URL"] = os.environ["TEST_REDIS_URL"]
os.environ["DISABLE_WORKERS"] = "1"
os.environ["STREAM_NAME"] = "test.rf.matches"

import pytest  # noqa: E402
import redis  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from rfam.config import get_settings  # noqa: E402
from rfam.db import AlertBase, IngestionBase, get_engine, session_factory  # noqa: E402


def _ensure_database(url: str) -> None:
    u = make_url(url)
    admin = create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        if not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": u.database}).first():
            conn.execute(text(f'CREATE DATABASE "{u.database}"'))
    admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def _schema():
    _ensure_database(os.environ["DATABASE_URL"])
    engine = get_engine()
    IngestionBase.metadata.create_all(engine)
    AlertBase.metadata.create_all(engine)
    yield


@pytest.fixture(autouse=True)
def clean_state():
    with get_engine().begin() as conn:
        tables = [t.name for t in [*IngestionBase.metadata.sorted_tables, *AlertBase.metadata.sorted_tables]]
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
    redis.Redis.from_url(get_settings().redis_url).flushdb()
    yield


@pytest.fixture
def session():
    with session_factory()() as s:
        yield s
