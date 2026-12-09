"""The configured database URL: where it comes from and how it is normalised."""

from __future__ import annotations

from database import connection


def test_postgres_urls_use_the_installed_driver():
    assert (
        connection.normalise_database_url("postgres://u:p@h:5432/db")
        == "postgresql+psycopg://u:p@h:5432/db"
    )
    assert (
        connection.normalise_database_url("postgresql://u:p@h/db?sslmode=require")
        == "postgresql+psycopg://u:p@h/db?sslmode=require"
    )
    assert (
        connection.normalise_database_url("postgresql+psycopg2://u:p@h/db")
        == "postgresql+psycopg://u:p@h/db"
    )
    assert connection.normalise_database_url("sqlite:///x.db") == "sqlite:///x.db"


def test_configured_url_makes_the_database_shared(monkeypatch):
    monkeypatch.setenv(
        "STUDIOAGENT_DATABASE_URL", "  postgres://leads:hunter2@db.example.com/db  "
    )
    assert connection.database_url() == (
        "postgresql+psycopg://leads:hunter2@db.example.com/db"
    )
    assert connection.is_shared_database() is True


def test_no_configured_url_uses_the_local_file(monkeypatch):
    monkeypatch.delenv("STUDIOAGENT_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert connection.database_url().startswith("sqlite:///")
    assert connection.is_shared_database() is False
