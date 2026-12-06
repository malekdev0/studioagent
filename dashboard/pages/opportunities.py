"""Opportunities page: run analysis, review evidence and inspect lead scores."""

from __future__ import annotations

import html
from typing import Optional

import pandas as pd
import streamlit as st
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from config.categories import category_label
from config.countries import country_name
from config.settings import (
    AppSettings,
    ScoringSettings,
    load_settings,
    save_settings,
)
from dashboard import components as ui
from database.models import Business, Opportunity
from opportunities.engine import (
    OpportunityEngine,
    analysis_stats,
    count_opportunities_for,
    latest_score_ranked_subquery,
    opportunities_for,
    opportunity_counts_by_rule,
    top_opportunity_labels,
)
from opportunities.rules import CONFIDENCE_LABELS, RULE_BY_KEY, rule_label
from opportunities.scoring import (
    PRIORITIES,
    PRIORITY_LABELS,
    PRIORITY_ORDER,
    score_explanation_lines,
)

LAST_RESULT_KEY = "opportunity_last_result"

PRIORITY_TONES = {"hot": "red", "warm": "amber", "cold": "accent", "low": "neutral"}


def render(session: Session) -> None:
    settings = load_settings(session)
    stats = analysis_stats(session)

    ui.page_header(
        "Opportunities",
        "Rule-based needs detected from stored business data and website inspections. "
        "Every score is a written sum of its parts — no AI, no hidden weighting.",
    )

    last_result = st.session_state.get(LAST_RESULT_KEY)
    if last_result:
        st.success(last_result)
        if st.button("Dismiss", key="dismiss_last_analysis"):
            st.session_state.pop(LAST_RESULT_KEY, None)
            st.rerun()

    ui.metrics(
        [
            (
                "Leads analysed",
                f"{ui.format_int(stats['analysed'])} / {ui.format_int(stats['total_businesses'])}",
                "Scored at least once",
            ),
            ("Hot leads", ui.format_int(stats["hot"]), "Priority hot"),
            ("Warm leads", ui.format_int(stats["warm"]), "Priority warm"),
            ("Opportunities", ui.format_int(stats["opportunities"]), "Across all leads"),
            ("Average score", f"{stats['average_score']}", "Out of 100"),
        ]
    )

    leads_tab, needs_tab, settings_tab = st.tabs(
        ["Scored leads", "Detected needs", "Scoring settings"]
    )
    with leads_tab:
        _render_leads_tab(session, settings, stats)
    with needs_tab:
        _render_needs_tab(session)
    with settings_tab:
        _render_settings_tab(session, settings)


def _render_leads_tab(
    session: Session, settings: AppSettings, stats: dict[str, int]
) -> None:
    ui.section("Lead analysis", "Runs locally; no network requests")
    ui.note(
        "Analysis re-runs for leads that have never been scored, whose stored data changed, "
        "or that received a new website inspection. Existing opportunities are refreshed, "
        "not duplicated."
    )

    col_run, col_force = st.columns([2, 1], gap="medium")
    with col_run:
        run = st.button(
            f"Analyse up to {settings.scoring.max_leads_per_run} lead(s)",
            type="primary",
            use_container_width=True,
        )
    with col_force:
        force = st.checkbox(
            "Re-analyse every lead",
            value=False,
            help="Ignore staleness and score all leads in this batch.",
        )

    if run:
        engine = OpportunityEngine(settings.scoring)
        try:
            with st.spinner("Detecting opportunities and scoring leads…"):
                result = engine.run(session, force=force)
        except Exception as exc:  # noqa: BLE001 - surface errors instead of crashing
            st.error(f"Lead analysis failed: {exc}")
        else:
            if result.leads_selected == 0:
                st.info("Every lead is already up to date. Use \"Re-analyse every lead\" to refresh.")
            else:
                message = result.summary()
                if result.failures:
                    message += f" ({len(result.failures)} lead(s) failed)"
                st.session_state[LAST_RESULT_KEY] = message
                st.rerun()

    if stats["analysed"] == 0:
        ui.empty_state(
            "No scores yet",
            "Run the analysis to detect opportunities and score every stored lead.",
        )
        return

    ui.section("Scored leads", "Highest score first")

    with st.form("score_filters"):
        col1, col2, col3, col4 = st.columns([2, 1, 1, 1])
        with col1:
            search = st.text_input(
                "Search", placeholder="Business name, city or address", key="score_search"
            )
        with col2:
            priority = st.selectbox(
                "Priority",
                ["All"] + list(PRIORITIES),
                format_func=lambda p: "All priorities" if p == "All" else PRIORITY_LABELS[p],
            )
        with col3:
            order = st.selectbox("Order by", ["Score (high to low)", "Newest discovery"])
        with col4:
            only_scored = st.checkbox("Only scored leads", value=True)
        st.form_submit_button("Apply filters")

    latest = latest_score_ranked_subquery()
    query = select(
        Business,
        latest.c.score,
        latest.c.priority,
        latest.c.calculated_at,
    )
    if only_scored:
        query = query.join(latest, latest.c.business_id == Business.id)
    else:
        query = query.outerjoin(latest, latest.c.business_id == Business.id)

    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                Business.name.ilike(term),
                Business.city.ilike(term),
                Business.address.ilike(term),
            )
        )
    if priority != "All" and only_scored:
        query = query.where(latest.c.priority == priority)

    if order == "Score (high to low)":
        query = query.order_by(latest.c.score.desc().nulls_last(), Business.id.asc())
    else:
        query = query.order_by(Business.discovered_at.desc(), Business.id.desc())

    rows = session.execute(query.limit(1000)).all()
    if not rows:
        ui.empty_state("Nothing in this view", "No lead matches the selected filters.")
        return

    business_ids = [business.id for business, _score, _priority, _calculated in rows]
    opportunity_counts = count_opportunities_for(session, business_ids)
    top_labels = top_opportunity_labels(session, business_ids)

    frame = pd.DataFrame(
        [
            {
                "id": business.id,
                "Business": business.name,
                "Industry": category_label(business.category),
                "Country": country_name(business.country),
                "City": business.city or "—",
                "Score": str(score) if score is not None else "—",
                "Priority": PRIORITY_LABELS.get(priority_value, "—")
                if priority_value
                else "Not scored",
                "Opportunities": opportunity_counts.get(business.id, 0),
                "Main need": top_labels.get(business.id, "—"),
                "Status": business.status.replace("_", " ").title(),
            }
            for business, score, priority_value, _calculated in rows
        ]
    )

    selected_id: Optional[int] = None
    try:
        event = st.dataframe(
            frame.drop(columns=["id"]),
            use_container_width=True,
            hide_index=True,
            height=min(560, 80 + 35 * len(frame)),
            on_select="rerun",
            selection_mode="single-row",
            key="score_table",
            column_config={
                "Score": st.column_config.TextColumn(width="small"),
                "Main need": st.column_config.TextColumn(width="medium"),
            },
        )
        selected_rows = event.selection.rows if event and event.selection else []
        if selected_rows:
            selected_id = int(frame.iloc[selected_rows[0]]["id"])
    except Exception:  # noqa: BLE001 - older Streamlit versions lack selection events
        st.dataframe(frame.drop(columns=["id"]), use_container_width=True, hide_index=True)

    if selected_id is None:
        ui.note("Select a row to see the score breakdown and its evidence.")
        return

    business = session.get(Business, selected_id)
    if business is not None:
        _render_lead_detail(session, business)


def _render_lead_detail(session: Session, business: Business) -> None:
    ui.section("Score breakdown", "Every point below comes from a rule and stored data")

    latest = latest_score_ranked_subquery()
    row = session.execute(
        select(latest.c.score, latest.c.priority, latest.c.explanation, latest.c.calculated_at)
        .where(latest.c.business_id == business.id)
    ).first()

    st.markdown(f"### {html.escape(business.name)}")
    if row is None:
        ui.note("This lead has no stored score yet.")
        return

    score, priority, explanation, calculated_at = row
    st.markdown(
        ui.pill(
            f"{score}/100 · {PRIORITY_LABELS.get(priority, priority)}",
            PRIORITY_TONES.get(priority, "neutral"),
        )
        + " "
        + ui.pill(category_label(business.category), "neutral")
        + (f" {ui.pill(country_name(business.country), 'neutral')}" if business.country else ""),
        unsafe_allow_html=True,
    )
    st.caption(f"Scored {ui.format_datetime(calculated_at)}")

    lines = score_explanation_lines(explanation)
    if lines:
        for line in lines:
            st.markdown(f"- {html.escape(line)}")

    opportunities = opportunities_for(session, business.id)
    if not opportunities:
        ui.note("No concrete opportunity is currently detected for this lead.")
        return

    ui.section("Detected opportunities", "Each entry keeps the evidence that triggered it")
    for opportunity in opportunities:
        confidence = CONFIDENCE_LABELS.get(opportunity.confidence, opportunity.confidence)
        st.markdown(
            f"**{html.escape(rule_label(opportunity.category))}** "
            f"{ui.pill(confidence, 'green' if opportunity.confidence == 'high' else 'amber')}",
            unsafe_allow_html=True,
        )
        st.markdown(f"{html.escape(opportunity.description)}")
        if opportunity.evidence:
            st.caption(opportunity.evidence)
        if opportunity.source_url:
            st.markdown(f"[Open the page checked]({opportunity.source_url})")


def _render_needs_tab(session: Session) -> None:
    ui.section("Detected needs", "Grouped by rule across all analysed leads")
    counts = opportunity_counts_by_rule(session)
    if not counts:
        ui.empty_state(
            "No opportunities stored",
            "Run the lead analysis to detect missing websites, booking flows and more.",
        )
        return

    total = sum(count for _key, count in counts)
    frame = pd.DataFrame(
        [
            {"Need": rule_label(key), "Leads": count}
            for key, count in counts
        ]
    )
    st.dataframe(frame, use_container_width=True, hide_index=True, height=min(360, 80 + 35 * len(frame)))
    st.caption(f"{total:,} opportunity record(s) across {len(counts)} rule(s).")

    ui.section("Businesses with this need", "Newest detection first")
    options = ["All"] + [key for key, _count in counts]
    choice = st.selectbox(
        "Need",
        options,
        format_func=lambda key: "All needs"
        if key == "All"
        else f"{rule_label(key)} ({dict(counts).get(key, 0)})",
    )

    query = select(Business, Opportunity).join(
        Opportunity, Opportunity.business_id == Business.id
    )
    if choice != "All":
        query = query.where(Opportunity.category == choice)
    rows = session.execute(
        query.order_by(Opportunity.detected_at.desc(), Business.id.asc()).limit(500)
    ).all()
    if not rows:
        ui.empty_state("Nothing in this view", "No lead carries the selected need.")
        return

    frame = pd.DataFrame(
        [
            {
                "Business": business.name,
                "Industry": category_label(business.category),
                "Country": country_name(business.country),
                "Need": rule_label(opportunity.category),
                "Confidence": CONFIDENCE_LABELS.get(
                    opportunity.confidence, opportunity.confidence
                ),
                "Evidence": (opportunity.evidence or "")[:220],
                "Website": business.website or "Not listed",
            }
            for business, opportunity in rows
        ]
    )
    st.dataframe(
        frame,
        use_container_width=True,
        hide_index=True,
        height=min(560, 80 + 35 * len(frame)),
        column_config={"Evidence": st.column_config.TextColumn(width="large")},
    )


def _render_settings_tab(session: Session, settings: AppSettings) -> None:
    scoring = settings.scoring
    ui.section("Scoring settings", "Saved to your local database")
    ui.note(
        "Thresholds only decide which priority label a score receives. The score itself is "
        "the sum of the detected opportunities, contactability, recency and lead status."
    )

    with st.form("scoring_config"):
        col1, col2, col3 = st.columns(3)
        with col1:
            hot = st.number_input(
                "Hot from",
                min_value=0,
                max_value=100,
                value=scoring.hot_threshold,
                help="Scores at or above this are hot leads.",
            )
        with col2:
            warm = st.number_input(
                "Warm from",
                min_value=0,
                max_value=100,
                value=scoring.warm_threshold,
            )
        with col3:
            cold = st.number_input(
                "Cold from",
                min_value=0,
                max_value=100,
                value=scoring.cold_threshold,
            )
        max_leads = st.number_input(
            "Leads per analysis batch",
            min_value=1,
            max_value=5000,
            value=scoring.max_leads_per_run,
            step=50,
        )
        submitted = st.form_submit_button("Save scoring settings", type="primary")

    if submitted:
        try:
            new_settings = AppSettings(
                discovery=settings.discovery,
                inspection=settings.inspection,
                scoring=ScoringSettings(
                    max_leads_per_run=int(max_leads),
                    hot_threshold=int(hot),
                    warm_threshold=int(warm),
                    cold_threshold=int(cold),
                ),
            )
        except Exception as exc:  # noqa: BLE001 - validation message to the user
            st.error(f"Invalid scoring settings: {exc}")
        else:
            save_settings(session, new_settings)
            st.success("Scoring settings saved.")
            st.rerun()

    ui.note(
        "Scores favour leads with several concrete needs and a way to reach them, and "
        "down-weight leads you already marked contacted, interested or a client. "
        "They are prioritisation hints, not predictions."
    )
