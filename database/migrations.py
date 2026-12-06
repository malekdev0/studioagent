"""Reliable additive schema upgrades for the local SQLite database.

New tables are created by SQLAlchemy. Because the application ships to a solo
developer's machine, columns added to existing models in later phases must also
be applied to an existing database file without data loss -- that is what this
module does, using SQLite's ALTER TABLE ADD COLUMN.
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect
from sqlalchemy.engine import Engine

from database.models import Base

logger = logging.getLogger(__name__)


def ensure_schema(engine: Engine) -> list[str]:
    """Create missing tables and add missing nullable columns. Returns applied DDL."""
    Base.metadata.create_all(engine)

    applied: list[str] = []
    inspector = inspect(engine)

    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            if not inspector.has_table(table.name):
                continue
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing:
                    continue
                column_type = column.type.compile(dialect=engine.dialect)
                statement = (
                    f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {column_type}'
                )
                logger.info("Applying schema upgrade: %s", statement)
                connection.exec_driver_sql(statement)
                applied.append(statement)
                existing.add(column.name)

    return applied
