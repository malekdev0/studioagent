"""Shared helpers for the user's business category filter.

The filter is stored in the discovery settings (`excluded_categories`) so it
survives restarts and applies everywhere: planning, discovery claims, website
inspection, lead scoring and every list in the dashboard. Excluding a category
never deletes stored businesses; it only hides them and stops new work on them.
"""

from __future__ import annotations

from typing import Sequence

from sqlalchemy import or_

from config.settings import AppSettings
from database.models import Business


def excluded_categories(settings: AppSettings) -> list[str]:
    """Category keys the user filtered out, in a stable order."""
    return list(settings.discovery.excluded_categories)


def hide_excluded(query, settings: AppSettings):
    """Add the exclusion to a query that selects or joins Business.

    Businesses without a category are always kept: the filter names categories,
    not missing data.
    """
    keys = excluded_categories(settings)
    if not keys:
        return query
    return query.where(
        or_(Business.category.is_(None), Business.category.notin_(keys))
    )


def business_conditions(settings: AppSettings) -> Sequence:
    """The WHERE conditions equivalent to `hide_excluded`, for count queries."""
    keys = excluded_categories(settings)
    if not keys:
        return ()
    return (or_(Business.category.is_(None), Business.category.notin_(keys)),)
