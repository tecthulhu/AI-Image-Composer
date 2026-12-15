from collections.abc import Generator

import pytest
from _testdb import create_test_engine, dispose_test_engine
from apps.api.dependencies import get_db_session
from apps.api.main import app, reset_rate_limiter_state
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture(autouse=True)
def reset_rate_limiter() -> Generator[None, None, None]:
    reset_rate_limiter_state()
    yield
    reset_rate_limiter_state()


@pytest.fixture()
def db_client() -> TestClient:
    engine = create_test_engine()
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db() -> Generator[Session, None, None]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db_session] = override_get_db
    with TestClient(app) as client:
        yield client

    app.dependency_overrides.clear()
    dispose_test_engine(engine)
