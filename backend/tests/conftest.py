"""Shared pytest fixtures for isolated backend testing."""

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path) -> Generator[TestClient, None, None]:
    """Provide a TestClient in explicit test mode backed by an isolated temporary SQLite DB."""
    db_path = tmp_path / "test_looma.db"
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth_client(tmp_path: Path) -> Generator[tuple[TestClient, str], None, None]:
    """Provide a TestClient in production mode with a required local bearer token."""
    token = "test-local-session-token"
    db_path = tmp_path / "test_looma_auth.db"
    settings = Settings(
        environment="production",
        database_url=f"sqlite:///{db_path}",
        api_token=token,
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as test_client:
        yield test_client, token
