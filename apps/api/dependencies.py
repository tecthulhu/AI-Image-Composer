from collections.abc import Generator
from functools import lru_cache

from apps.api.db.session import get_session_local
from apps.api.services.artifact_store import LocalArtifactStore
from sqlalchemy.orm import Session


def get_db_session() -> Generator[Session, None, None]:
    db = get_session_local()()
    try:
        yield db
    finally:
        db.close()


@lru_cache(maxsize=1)
def get_artifact_store() -> LocalArtifactStore:
    """The process-wide artifact store (created on first use, not at import).

    Override in tests with ``app.dependency_overrides[get_artifact_store]``.
    """
    return LocalArtifactStore.from_env()
