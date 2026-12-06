"""Overview page: live metrics computed from stored businesses.

Every number is calculated from the local database and respects the business
category filter. The reads are cached for a few seconds, so switching widgets
does not re-run all of these aggregate queries.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from config.settings import load_settings
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard.filters import excluded_categories


def render(session: Session) -> None:
    settings = load_settings(session)
    hidden = excluded_categories(settings)
    snapshot = data_cache.overview_snapshot(
        tuple(hidden), data_cache.current_db()
    )

    ui.page_header(
        "Overview",
        "Every number on this page is calculated from businesses stored in your local database.",
    )
    if hidden:
        st.caption(
            f"{len(hidden)} filtered categor(ies) are left out of these numbers."
        )

    ui.metrics(
        [
            ("Businesses discovered", ui.format_int(snapshot["total"]), "All sources"),
            ("New today", ui.format_int(snapshot["new_today"]), "Since 00:00 UTC"),
            (
                "Countries covered",
                ui.format_int(snapshot["countries"]),
                "With at least one business",
            ),
            (
                "No website listed",
                ui.format_int(snapshot["without_website"]),
                "Source provided no URL",
            ),
            ("Favourites", ui.format_int(snapshot["favourite"]), "Marked by you"),
        ]
    )

    if snapshot["total"] == 0:
        ui.section("Nothing discovered yet")
        ui.empty_state(
            "Your lead database is empty",
            "Press Start autopilot in the sidebar; the Overview fills as loops finish.",
        )
        return

    left, right = st.columns(2, gap="large")

    with left:
        ui.section("Businesses by country", "Top 10 of all discovered records")
        frame = pd.DataFrame(snapshot["by_country"])
        if frame.empty:
            ui.empty_state("No country data", "Country values were not provided by the source.")
        else:
            st.bar_chart(frame.set_index("Country"), color="#7c8cff", height=300)

    with right:
        ui.section("Businesses by industry", "Top 10 categories")
        frame = pd.DataFrame(snapshot["by_industry"])
        if frame.empty:
            ui.empty_state("No industry data", "Categories are assigned during discovery.")
        else:
            st.bar_chart(frame.set_index("Industry"), color="#38e0c8", height=300)

    ui.section("Discovery activity", "Businesses stored per day over the last 30 days")
    activity = pd.DataFrame(snapshot["activity"])
    activity["Date"] = pd.to_datetime(activity["Date"])
    st.line_chart(activity.set_index("Date"), color="#7c8cff", height=240)

    ui.section("Latest discoveries", "Newest records first")
    st.dataframe(
        pd.DataFrame(snapshot["latest"]),
        use_container_width=True,
        hide_index=True,
        height=320,
    )

    ui.note(
        "Website inspection results are on the Websites page; detected opportunities and "
        "lead scores are on the Opportunities page. Nothing on this page is simulated."
    )
