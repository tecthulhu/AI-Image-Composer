"""Shared test database setup.

Tests default to in-memory SQLite. Set AIIC_TEST_DATABASE_URL to a disposable
Postgres database to run the same suite against Postgres (as CI does). Every
table in that database is dropped and recreated per test, so never point it at
a database you care about.
"""

import os

from apps.api.db import models  # noqa: F401  (register tables on Base.metadata)
from apps.api.db.base import Base
from sqlalchemy import Engine, create_engine
from sqlalchemy.pool import StaticPool

TEST_DATABASE_URL_ENV = "AIIC_TEST_DATABASE_URL"


def create_test_engine() -> Engine:
    url = os.getenv(TEST_DATABASE_URL_ENV)
    if url:
        engine = create_engine(url)
        Base.metadata.drop_all(bind=engine)
    else:
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    Base.metadata.create_all(bind=engine)
    return engine


def dispose_test_engine(engine: Engine) -> None:
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
