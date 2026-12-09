"""Database engine/session management.

By default the app uses a SQLite file next to the code. On a host that rebuilds
the app from Git (Streamlit Community Cloud included) that file is erased on
every restart, so a hosted Postgres database can be set instead:

* ``DATABASE_URL`` in Streamlit secrets (the setting the app documents), or
* ``STUDIOAGENT_DATABASE_URL``, used by the tests and by a local run.

The value is a normal connection URL: ``postgresql://user:pass@host/db``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "studioagent.db"

# Secret (or environment variable) with a full database URL.
DATABASE_URL_ENV = "STUDIOAGENT_DATABASE_URL"
SHARED_URL_SECRET = "DATABASE_URL"

_engine: Engine | None = None
_session_factory: sessionmaker | None = None


def _configured_value(name: str) -> str | None:
    """Read a setting from Streamlit secrets first, then the environment."""
    try:
        import streamlit as st

        try:
            value = st.secrets[name]
        except Exception:  # noqa: BLE001 - no secrets file, or not in Streamlit
            value = None
        if value:
            return str(value).strip()
    except Exception:  # noqa: BLE001 - Streamlit is not importable in a plain script
        pass
    value = os.environ.get(name)
    return value.strip() if value else None


def normalise_database_url(url: str) -> str:
    """Turn a pasted URL into one SQLAlchemy can use with the installed driver."""
    url = url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    for prefix in ("postgresql+psycopg2://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def database_url() -> str:
    """The database URL: a configured one, else the local SQLite file."""
    configured = _configured_value(DATABASE_URL_ENV) or _configured_value(
        SHARED_URL_SECRET
    )
    if configured:
        return normalise_database_url(configured)
    DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"


def is_shared_database() -> bool:
    """True when the data lives in a remote database, not in a local file."""
    return not database_url().startswith("sqlite")


def _create_engine(url: str) -> Engine:
    connect_args: dict[str, object] = {}
    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False, "timeout": 30}
        engine = create_engine(url, future=True, connect_args=connect_args)

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=30000")
            finally:
                cursor.close()

        return engine

    # A hosted database may drop an idle connection; check before using it and
    # recycle it now and then, so a long-running autopilot never hits a dead one.
    return create_engine(
        url,
        future=True,
        pool_pre_ping=True,
        pool_recycle=300,
    )


def get_engine() -> Engine:
    global _engine, _session_factory
    if _engine is None:
        _engine = _create_engine(database_url())
        _session_factory = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def get_session_factory() -> sessionmaker:
    if _session_factory is None:
        get_engine()
    assert _session_factory is not None
    return _session_factory


def init_db(engine: Engine | None = None) -> None:
    """Create the schema (and apply additive upgrades) if needed."""
    from database import models  # noqa: F401 - ensure models are registered
    from database.migrations import ensure_schema

    ensure_schema(engine or get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session scope: commit on success, roll back on error."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def dispose_engine() -> None:
    """Dispose the cached engine (used by tests)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None
