"""Overview page: live metrics computed from stored businesses.

Every number is calculated from the local database and respects the business
category filter, so hidden categories never inflate a count or a chart.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from config.categories import category_label
from config.countries import country_name
from config.settings import load_settings
from dashboard import components as ui
from dashboard.filters import business_conditions, excluded_categories, hide_excluded
from database.models import Business, utcnow


def render(session: Session) -> None:
    settings = load_settings(session)
    condition = business_conditions(settings)
    hidden = excluded_categories(settings)

    ui.page_header(
        "Overview",
        "Every number on this page is calculated from businesses stored in your local database.",
    )
    if hidden:
        st.caption(
            f"{len(hidden)} filtered categor(ies) are left out of these numbers."
        )

    total = int(
        session.scalar(select(func.count(Business.id)).where(*condition)) or 0
    )
    day_start = datetime.combine(utcnow().date(), datetime.min.time())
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

    ui.metrics(
        [
            ("Businesses discovered", ui.format_int(total), "All sources"),
            ("New today", ui.format_int(new_today), "Since 00:00 UTC"),
            ("Countries covered", ui.format_int(countries), "With at least one business"),
            ("No website listed", ui.format_int(without_website), "Source provided no URL"),
            ("Favourites", ui.format_int(favourite), "Marked by you"),
        ]
    )

    if total == 0:
        ui.section("Nothing discovered yet")
        ui.empty_state(
            "Your lead database is empty",
            "Press Start autopilot in the sidebar; the Overview fills as loops finish.",
        )
        return

    left, right = st.columns(2, gap="large")

    with left:
        ui.section("Businesses by country", "Top 10 of all discovered records")
        rows = session.execute(
            select(Business.country, func.count(Business.id))
            .where(Business.country.is_not(None), *condition)
            .group_by(Business.country)
            .order_by(func.count(Business.id).desc())
            .limit(10)
        ).all()
        frame = pd.DataFrame(
            [{"Country": country_name(code), "Businesses": count} for code, count in rows]
        )
        if frame.empty:
            ui.empty_state("No country data", "Country values were not provided by the source.")
        else:
            st.bar_chart(frame.set_index("Country"), color="#6d7cff", height=300)

    with right:
        ui.section("Businesses by industry", "Top 10 categories")
        rows = session.execute(
            select(Business.category, func.count(Business.id))
            .where(Business.category.is_not(None), *condition)
            .group_by(Business.category)
            .order_by(func.count(Business.id).desc())
            .limit(10)
        ).all()
        frame = pd.DataFrame(
            [
                {"Industry": category_label(code), "Businesses": count}
                for code, count in rows
            ]
        )
        if frame.empty:
            ui.empty_state("No industry data", "Categories are assigned during discovery.")
        else:
            st.bar_chart(frame.set_index("Industry"), color="#38bdf8", height=300)

    ui.section("Discovery activity", "Businesses stored per day over the last 30 days")
    since = utcnow() - timedelta(days=29)
    rows = session.execute(
        select(func.date(Business.discovered_at), func.count(Business.id))
        .where(
            Business.discovered_at >= datetime.combine(since.date(), datetime.min.time()),
            *condition,
        )
        .group_by(func.date(Business.discovered_at))
        .order_by(func.date(Business.discovered_at))
    ).all()
    counts = {str(day): int(count) for day, count in rows}
    days = pd.date_range(end=utcnow().date(), periods=30, freq="D")
    activity = pd.DataFrame(
        {"Businesses": [counts.get(day.strftime("%Y-%m-%d"), 0) for day in days]},
        index=days,
    )
    st.line_chart(activity, color="#6d7cff", height=240)

    ui.section("Latest discoveries", "Newest records first")
    latest = session.scalars(
        hide_excluded(
            select(Business).order_by(
                Business.discovered_at.desc(), Business.id.desc()
            ),
            settings,
        ).limit(12)
    ).all()
    frame = pd.DataFrame(
        [
            {
                "Business": business.name,
                "Industry": category_label(business.category),
                "Country": country_name(business.country),
                "City": business.city or "—",
                "Website": business.website or "Not listed",
                "Source": business.source,
                "Discovered (UTC)": business.discovered_at.strftime("%Y-%m-%d %H:%M"),
            }
            for business in latest
        ]
    )
    st.dataframe(frame, use_container_width=True, hide_index=True, height=320)

    ui.note(
        "Website inspection results are on the Websites page; detected opportunities and "
        "lead scores are on the Opportunities page. Nothing on this page is simulated."
    )
