"""Small presentation helpers shared by dashboard pages."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Iterable, Optional, Sequence

import streamlit as st

from config.categories import category_label
from config.countries import country_name

TONE_BY_STATUS = {
    "done": "green",
    "pending": "neutral",
    "running": "accent",
    "failed": "red",
    "new": "accent",
    "interested": "green",
    "contacted": "amber",
    "replied": "green",
    "client": "green",
    "not_interested": "neutral",
    "archived": "neutral",
}


def page_header(title: str, subtitle: Optional[str] = None) -> None:
    subtitle_html = f'<div class="sa-page-sub">{html.escape(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f'<div class="sa-page-head"><div class="sa-page-title">{html.escape(title)}</div>'
        f"{subtitle_html}</div>",
        unsafe_allow_html=True,
    )


def section(title: str, subtitle: Optional[str] = None) -> None:
    subtitle_html = f'<div class="sa-section-sub">{html.escape(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f'<div class="sa-section"><div class="sa-section-title">{html.escape(title)}</div>'
        f"{subtitle_html}</div>",
        unsafe_allow_html=True,
    )


def metrics(items: Sequence[tuple[str, str, Optional[str]]]) -> None:
    columns = st.columns(len(items), gap="medium")
    for column, (label, value, hint) in zip(columns, items):
        hint_html = f'<div class="sa-card-hint">{html.escape(hint)}</div>' if hint else ""
        column.markdown(
            f'<div class="sa-card"><div class="sa-card-label">{html.escape(label)}</div>'
            f'<div class="sa-card-value">{html.escape(str(value))}</div>{hint_html}</div>',
            unsafe_allow_html=True,
        )


def pill(text: str, tone: str = "neutral") -> str:
    tone = tone if tone in {"neutral", "green", "amber", "red", "accent"} else "neutral"
    return f'<span class="sa-pill sa-pill-{tone}">{html.escape(text)}</span>'


def live_pill(text: str) -> str:
    """A green pill with the tiny live dot (opacity/transform animation only)."""
    return (
        f'<span class="sa-pill sa-pill-green"><span class="sa-live-dot"></span>'
        f"{html.escape(text)}</span>"
    )


def status_pill(status: str) -> str:
    label = status.replace("_", " ").title()
    return pill(label, TONE_BY_STATUS.get(status.lower(), "neutral"))


def empty_state(title: str, body: str) -> None:
    st.markdown(
        f'<div class="sa-empty"><div class="sa-empty-title">{html.escape(title)}</div>'
        f"{html.escape(body)}</div>",
        unsafe_allow_html=True,
    )


def key_values(rows: Iterable[tuple[str, str]]) -> None:
    items = "".join(
        f'<div class="sa-kv"><span class="sa-kv-key">{html.escape(key)}</span>'
        f'<span class="sa-kv-value">{html.escape(value)}</span></div>'
        for key, value in rows
    )
    st.markdown(items, unsafe_allow_html=True)


def note(text: str) -> None:
    st.markdown(f'<div class="sa-note">{html.escape(text)}</div>', unsafe_allow_html=True)


def format_int(value: Optional[int]) -> str:
    if value is None:
        return "0"
    return f"{int(value):,}"


def format_datetime(value: Optional[datetime]) -> str:
    if value is None:
        return "—"
    return value.strftime("%Y-%m-%d %H:%M") + " UTC"


def display_category(key: Optional[str]) -> str:
    return category_label(key)


def display_country(code: Optional[str]) -> str:
    return country_name(code)
