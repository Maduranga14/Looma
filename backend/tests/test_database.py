"""Tests for SQLite PRAGMA configuration and version compatibility."""

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text

from app.db.session import MIN_SQLITE_VERSION, create_db_engine


def test_sqlite_pragmas_configured(tmp_path: Path) -> None:
    db_path = tmp_path / "pragmas.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            fk = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
            journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar_one()
            busy_timeout = conn.execute(text("PRAGMA busy_timeout")).scalar_one()

        assert fk == 1
        assert str(journal_mode).lower() == "wal"
        assert busy_timeout == 5000
    finally:
        engine.dispose()


def test_sqlite_version_meets_returning_requirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert sqlite3.sqlite_version_info >= MIN_SQLITE_VERSION

    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 34, 0))
    with pytest.raises(RuntimeError, match="3.35.0"):
        create_db_engine(f"sqlite:///{tmp_path / 'old.db'}")
