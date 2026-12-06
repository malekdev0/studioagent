"""Business filter page: hide whole business categories from the app.

Excluding a category stops discovery from planning new searches for it, skips
its queued searches, leaves it out of website inspection and lead scoring, and
hides the stored businesses from every list and count in the dashboard. Nothing
is deleted, so removing the filter brings everything back.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from config.categories import ALL_CATEGORY_KEYS, CATEGORIES, category_label
from config.settings import DiscoverySettings, load_settings, save_settings
from dashboard import cache as data_cache
from dashboard import components as ui
from dashboard.filters import excluded_categories
from database.models import Business, DiscoveryJob, JobStatus

FLASH_KEY = "business_filter_flash"


def render(session: Session) -> None:
    settings = load_settings(session)
    excluded = excluded_categories(settings)
    active = [key for key in settings.discovery.categories if key not in excluded]

    ui.page_header(
        "Business filter",
        "Hide the business categories you do not work with. Filtered categories are never "
        "searched for again and their businesses disappear from every list and count.",
    )

    flash = st.session_state.pop(FLASH_KEY, None)
    if flash:
        st.success(flash)

    stored = dict(
        session.execute(
            select(Business.category, func.count(Business.id)).group_by(
                Business.category
            )
        ).all()
    )
    hidden_total = sum(int(stored.get(key, 0)) for key in excluded)

    ui.metrics(
        [
            ("Categories hidden", f"{len(excluded)}", "Never searched next loop"),
            (
                "Categories active",
                f"{len(active)} of {len(ALL_CATEGORY_KEYS)}",
                "Discovery may plan these",
            ),
            ("Businesses hidden", ui.format_int(hidden_total), "Kept, just not shown"),
            (
                "Businesses shown",
                ui.format_int(
                    int(session.scalar(select(func.count(Business.id))) or 0)
                    - hidden_total
                ),
                "What the dashboard counts",
            ),
        ]
    )

    with st.form("business_filter"):
        chosen = st.multiselect(
            "Categories to hide",
            options=list(ALL_CATEGORY_KEYS),
            default=excluded,
            format_func=lambda key: CATEGORIES[key].label,
            help="Searching, planning, inspection and scoring all skip the categories "
            "you hide here.",
        )
        submitted = st.form_submit_button(
            "Save business filter", key="save_business_filter", type="primary"
        )

    if submitted:
        try:
            discovery = DiscoverySettings(
                **{
                    **settings.discovery.model_dump(),
                    "excluded_categories": list(chosen),
                }
            )
            new_settings = settings.model_copy(update={"discovery": discovery})
        except Exception as exc:  # noqa: BLE001 - validation message
            st.error(f"That filter cannot be saved: {exc}")
        else:
            save_settings(session, new_settings)
            data_cache.clear()
            st.session_state[FLASH_KEY] = (
                f"Filter saved: {len(chosen)} category(ies) hidden. "
                "The running autopilot applies it to the next step."
            )
            st.rerun()

    if excluded:
        queued = int(
            session.scalar(
                select(func.count(DiscoveryJob.id)).where(
                    DiscoveryJob.category.in_(excluded),
                    DiscoveryJob.status.in_([JobStatus.PENDING, JobStatus.FAILED]),
                )
            )
            or 0
        )
        ui.note(
            f"{len(excluded)} category(ies) are hidden, including {queued} queued search(es) "
            "that will stay parked while the filter is on."
        )
    else:
        ui.note(
            "No category is hidden right now. Everything discovered is shown and searched."
        )

    ui.section(
        "Stored businesses by category",
        "Counts are from your local database, newest filters applied on the next render",
    )
    if not stored:
        ui.empty_state(
            "Nothing discovered yet",
            "Businesses appear here once the autopilot has stored some.",
        )
        return

    frame = pd.DataFrame(
        [
            {
                "Industry": category_label(key),
                "Businesses": count,
                "Status": "Hidden" if key in excluded else "Shown",
            }
            for key, count in sorted(
                stored.items(), key=lambda item: (-int(item[1]), category_label(item[0]))
            )
        ]
    )
    st.dataframe(frame, use_container_width=True, hide_index=True)
    ui.note(
        "Hiding a category is reversible and never deletes a record. Discovery only ever "
        "stores real OpenStreetMap data; nothing here is simulated."
    )
