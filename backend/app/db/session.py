"""SQLAlchemy engine and session factory helpers.

SQLite concurrency note:
    WAL mode (``PRAGMA journal_mode=WAL``) allows concurrent readers alongside a
    single writer, and ``PRAGMA busy_timeout=5000`` reduces transient lock
    errors. Future managed worker processes must still avoid uncoordinated
    concurrent writes (prefer short write transactions or a dedicated writer).
"""

import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

MIN_SQLITE_VERSION = (3, 35, 0)


def ensure_sqlite_parent_dir(database_url: str) -> None:
    """Ensure the parent directory for a file-backed SQLite database exists."""
    if not database_url.startswith("sqlite:///"):
        return
    raw_path = database_url.removeprefix("sqlite:///")
    if raw_path and raw_path != ":memory:":
        Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy engine configured for SQLite reliability when applicable."""
    connect_args: dict[str, Any] = {}
    is_file_sqlite = False
    if database_url.startswith("sqlite:///"):
        if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
            raise RuntimeError(
                f"SQLite >= {'.'.join(map(str, MIN_SQLITE_VERSION))} is required for "
                f"UPDATE ... RETURNING support (found {sqlite3.sqlite_version})."
            )
        connect_args["check_same_thread"] = False
        raw_path = database_url.removeprefix("sqlite:///")
        is_file_sqlite = bool(raw_path and raw_path != ":memory:")
        ensure_sqlite_parent_dir(database_url)

    engine = create_engine(database_url, connect_args=connect_args, future=True)

    if database_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if is_file_sqlite:
                cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a configured sessionmaker bound to the given engine."""
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db_session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Yield a database session and ensure it is closed after use."""
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
