"""Short-lived cached reads.

Streamlit reruns the whole script on every interaction, so the same aggregate
queries used to run several times per click (sidebar counts, page metrics, the
Overview charts). These helpers cache them for a few seconds, keyed by the
database URL and the active category filter, and every page still reads the
same numbers.

Caching is deliberately short (3 s) so the dashboard follows a running loop, and
pages that change settings call `clear()` so a save is visible immediately.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Sequence

import streamlit as st
from sqlalchemy import and_, func, or_, select

from config.categories import category_label
from config.countries import country_name
from config.settings import load_settings
from dashboard.gaps import GAP_ANY, gap_condition
from database.connection import database_url, session_scope
from database.models import Business, WebsiteInspection, utcnow
from inspection.service import latest_inspection_ranked_subquery
from opportunities.engine import analysis_stats

# The dashboard asks for the same counts on every rerun and on every two-second
# live refresh. A slightly longer life cuts the database round trips to a
# third without making a page look out of date; a write path still clears it.
CACHE_TTL_SECONDS = 10


def _hidden(excluded: Sequence[str]) -> list[str]:
    return list(excluded)


@st.cache_data(ttl=30, show_spinner=False, max_entries=4)
def dashboard_filters(db_url: str) -> tuple[str, ...]:
    """The category keys the user hid, for the live refresh blocks.

    Reading the settings on every two-second refresh costs one database round
    trip each time; the answer only changes when the user saves a filter, and
    that path clears this cache.
    """
    with session_scope() as session:
        return tuple(load_settings(session).discovery.excluded_categories)


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=16)
def sidebar_counts(excluded: tuple[str, ...], db_url: str) -> dict[str, int]:
    """Businesses, inspected sites, opportunities and hot leads for the sidebar."""
    hidden = _hidden(excluded)
    with session_scope() as session:
        analysis = analysis_stats(session, hidden)
        inspected_query = select(
            func.count(func.distinct(WebsiteInspection.business_id))
        ).join(Business, Business.id == WebsiteInspection.business_id)
        if hidden:
            inspected_query = inspected_query.where(
                Business.category.notin_(hidden)
            )
        inspected = int(session.scalar(inspected_query) or 0)
    return {
        "businesses": int(analysis["total_businesses"]),
        "inspected": inspected,
        "opportunities": int(analysis["opportunities"]),
        "hot": int(analysis["hot"]),
    }


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=16)
def opportunity_metrics(excluded: tuple[str, ...], db_url: str) -> dict[str, int]:
    """The Opportunities page header counts."""
    with session_scope() as session:
        return analysis_stats(session, _hidden(excluded))


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=16)
def overview_snapshot(excluded: tuple[str, ...], db_url: str) -> dict:
    """The charts shown in Autopilot → Statistics, ready for pandas."""
    hidden = _hidden(excluded)
    condition = [Business.category.notin_(hidden)] if hidden else []
    today = utcnow()

    with session_scope() as session:
        total = int(
            session.scalar(select(func.count(Business.id)).where(*condition)) or 0
        )
        day_start = datetime.combine(today.date(), datetime.min.time())
        new_today = int(
            session.scalar(
                select(func.count(Business.id)).where(
                    Business.discovered_at >= day_start, *condition
                )
            )
            or 0
        )
        countries = int(
            session.scalar(
                select(func.count(func.distinct(Business.country))).where(
                    Business.country.is_not(None), *condition
                )
            )
            or 0
        )
        without_website = int(
            session.scalar(
                select(func.count(Business.id)).where(
                    or_(Business.website.is_(None), Business.website == ""),
                    *condition,
                )
            )
            or 0
        )
        favourite = int(
            session.scalar(
                select(func.count(Business.id)).where(
                    Business.is_favorite.is_(True), *condition
                )
            )
            or 0
        )

        by_country = [
            {"Country": country_name(code), "Businesses": int(count)}
            for code, count in session.execute(
                select(Business.country, func.count(Business.id))
                .where(Business.country.is_not(None), *condition)
                .group_by(Business.country)
                .order_by(func.count(Business.id).desc())
                .limit(10)
            ).all()
        ]
        by_industry = [
            {"Industry": category_label(code), "Businesses": int(count)}
            for code, count in session.execute(
                select(Business.category, func.count(Business.id))
                .where(Business.category.is_not(None), *condition)
                .group_by(Business.category)
                .order_by(func.count(Business.id).desc())
                .limit(10)
            ).all()
        ]

        since = today - timedelta(days=29)
        counts_by_day = {
            str(day): int(count)
            for day, count in session.execute(
                select(func.date(Business.discovered_at), func.count(Business.id))
                .where(
                    Business.discovered_at
                    >= datetime.combine(since.date(), datetime.min.time()),
                    *condition,
                )
                .group_by(func.date(Business.discovered_at))
            ).all()
        }
        activity = []
        for offset in range(30):
            day = since + timedelta(days=offset)
            key = day.strftime("%Y-%m-%d")
            activity.append({"Date": key, "Businesses": counts_by_day.get(key, 0)})

        latest_query = select(Business).order_by(
            Business.discovered_at.desc(), Business.id.desc()
        )
        if hidden:
            latest_query = latest_query.where(*condition)
        latest = [
            {
                "Business": business.name,
                "Industry": category_label(business.category),
                "Country": country_name(business.country),
                "City": business.city or "—",
                "Website": business.website or "Not listed",
                "Source": business.source,
                "Discovered (UTC)": business.discovered_at.strftime("%Y-%m-%d %H:%M"),
            }
            for business in session.scalars(latest_query.limit(12)).all()
        ]

    return {
        "total": total,
        "new_today": new_today,
        "countries": countries,
        "without_website": without_website,
        "favourite": favourite,
        "by_country": by_country,
        "by_industry": by_industry,
        "activity": activity,
        "latest": latest,
    }


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=16)
def database_counts(excluded: tuple[str, ...], db_url: str) -> dict[str, int]:
    """Headline counts for the Database page, respecting the category filter."""
    hidden = _hidden(excluded)
    condition = [Business.category.notin_(hidden)] if hidden else []
    with session_scope() as session:
        total = int(
            session.scalar(select(func.count(Business.id)).where(*condition)) or 0
        )
        with_website = int(
            session.scalar(
                select(func.count(Business.id)).where(
                    and_(Business.website.is_not(None), Business.website != ""),
                    *condition,
                )
            )
            or 0
        )
        inspected = int(
            session.scalar(
                select(func.count(func.distinct(WebsiteInspection.business_id)))
                .join(Business, Business.id == WebsiteInspection.business_id)
                .where(*condition)
            )
            or 0
        )
        analysis = analysis_stats(session, hidden)
    return {
        "total": total,
        "with_website": with_website,
        "no_website": total - with_website,
        "inspected": inspected,
        "opportunities": int(analysis["opportunities"]),
        "hot": int(analysis["hot"]),
        "average_score": int(analysis["average_score"]),
    }


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=16)
def database_facets(db_url: str) -> dict[str, list[str]]:
    """Distinct countries and industries actually stored, for the filter menus."""
    with session_scope() as session:
        countries = sorted(
            code
            for (code,) in session.execute(
                select(Business.country).where(Business.country.is_not(None)).distinct()
            ).all()
        )
        categories = sorted(
            code
            for (code,) in session.execute(
                select(Business.category).where(Business.category.is_not(None)).distinct()
            ).all()
        )
    return {"countries": countries, "categories": categories}


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False, max_entries=16)
def web_gap_counts(excluded: tuple[str, ...], db_url: str) -> dict[str, int]:
    """How many businesses carry each web-presence gap."""
    hidden = _hidden(excluded)
    base = [Business.category.notin_(hidden)] if hidden else []
    latest = latest_inspection_ranked_subquery()

    with session_scope() as session:
        total = int(
            session.scalar(select(func.count(Business.id)).where(*base)) or 0
        )

        def count_for(gap: str) -> int:
            query = (
                select(func.count(func.distinct(Business.id)))
                .select_from(Business)
                .outerjoin(latest, latest.c.business_id == Business.id)
                .outerjoin(
                    WebsiteInspection,
                    WebsiteInspection.id == latest.c.inspection_id,
                )
                .where(*base, gap_condition(gap))
            )
            return int(session.scalar(query) or 0)

        return {
            "total": total,
            "any": count_for(GAP_ANY),
            "no_website": count_for("no_website"),
            "social_only": count_for("social_only"),
            "unreachable": count_for("unreachable"),
            "not_mobile": count_for("not_mobile"),
        }


def current_db() -> str:
    """Cache key component; a different database never reuses another's counts."""
    return database_url()


def clear() -> None:
    """Drop cached reads after a change the user just made."""
    dashboard_filters.clear()
    sidebar_counts.clear()
    opportunity_metrics.clear()
    overview_snapshot.clear()
    database_counts.clear()
    database_facets.clear()
    web_gap_counts.clear()
