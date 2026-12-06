"""Professional dark dashboard styling for Streamlit."""

from __future__ import annotations

import streamlit as st

CSS = """
<style>
:root {
  --sa-bg: #0b0f14;
  --sa-surface: #131b25;
  --sa-surface-2: #0f151d;
  --sa-border: #1e2836;
  --sa-text: #e6edf3;
  --sa-muted: #8b98a9;
  --sa-accent: #6d7cff;
}

html, body, [class*="css"] {
  font-family: "Inter", "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif;
}

.stApp {
  background: radial-gradient(1200px 700px at 8% -12%, rgba(109, 124, 255, 0.10), transparent 60%), var(--sa-bg);
}

header[data-testid="stHeader"] { background: transparent; }

.block-container {
  padding-top: 2.2rem;
  padding-bottom: 3.5rem;
  max-width: 1400px;
}

section[data-testid="stSidebar"] {
  background: #0c1219;
  border-right: 1px solid var(--sa-border);
}
section[data-testid="stSidebar"] .block-container { padding-top: 1.4rem; }

/* Brand */
.sa-brand { display: flex; align-items: center; gap: 0.65rem; margin-bottom: 0.2rem; }
.sa-brand-mark {
  width: 34px; height: 34px; border-radius: 10px;
  background: linear-gradient(135deg, #6d7cff, #38bdf8);
  display: flex; align-items: center; justify-content: center;
  color: #05070a; font-weight: 800; font-size: 0.95rem;
}
.sa-brand-name { font-size: 1.02rem; font-weight: 700; color: #f0f6fc; letter-spacing: -0.01em; }
.sa-brand-sub { font-size: 0.7rem; color: #64748b; letter-spacing: 0.06em; text-transform: uppercase; }
.sa-sidebar-foot { font-size: 0.72rem; color: #5f6d7e; line-height: 1.5; margin-top: 1.2rem; }

/* Headers */
.sa-page-head { margin-bottom: 1.5rem; }
.sa-page-title { font-size: 1.85rem; font-weight: 700; color: #f0f6fc; letter-spacing: -0.025em; }
.sa-page-sub { color: var(--sa-muted); font-size: 0.92rem; margin-top: 0.3rem; max-width: 900px; }

.sa-section { margin: 1.7rem 0 0.65rem; }
.sa-section-title { font-size: 1.02rem; font-weight: 600; color: var(--sa-text); }
.sa-section-sub { font-size: 0.8rem; color: #7d8b9d; margin-top: 0.15rem; }

/* Metric cards */
.sa-card {
  background: linear-gradient(180deg, #131b25, #0f151d);
  border: 1px solid var(--sa-border);
  border-radius: 14px;
  padding: 0.95rem 1.05rem;
  min-height: 106px;
}
.sa-card-label { font-size: 0.71rem; letter-spacing: 0.09em; text-transform: uppercase; color: #7d8b9d; }
.sa-card-value { font-size: 1.85rem; font-weight: 700; color: #f0f6fc; line-height: 1.15; margin-top: 0.32rem; }
.sa-card-hint { font-size: 0.75rem; color: #6f7d8f; margin-top: 0.28rem; }

/* Pills */
.sa-pill {
  display: inline-block; border-radius: 999px; padding: 0.1rem 0.55rem;
  font-size: 0.7rem; font-weight: 600; letter-spacing: 0.02em;
}
.sa-pill-neutral { background: #1b2430; color: #9fb0c2; }
.sa-pill-green { background: rgba(52, 211, 153, 0.14); color: #34d399; }
.sa-pill-amber { background: rgba(251, 191, 36, 0.14); color: #fbbf24; }
.sa-pill-red { background: rgba(248, 113, 113, 0.14); color: #f87171; }
.sa-pill-accent { background: rgba(109, 124, 255, 0.16); color: #9aa6ff; }

/* Misc */
.sa-empty {
  border: 1px dashed #223044; border-radius: 14px; padding: 1.5rem;
  color: var(--sa-muted); background: var(--sa-surface-2); margin: 0.6rem 0; font-size: 0.88rem;
}
.sa-empty-title { font-weight: 600; color: #dbe6f2; margin-bottom: 0.3rem; }

.sa-kv {
  display: flex; justify-content: space-between; gap: 1rem;
  padding: 0.38rem 0; border-bottom: 1px solid #16202c; font-size: 0.87rem;
}
.sa-kv:last-child { border-bottom: none; }
.sa-kv-key { color: #7d8b9d; }
.sa-kv-value { color: #dbe6f2; text-align: right; word-break: break-word; }

.sa-note {
  font-size: 0.78rem; color: #7d8b9d; background: var(--sa-surface-2);
  border-left: 2px solid #2b3a4d; padding: 0.55rem 0.8rem; border-radius: 6px; margin-top: 1rem;
}

/* Streamlit widget polish */
div[data-testid="stDataFrame"] { border: 1px solid var(--sa-border); border-radius: 12px; }
.stButton > button { border-radius: 10px; font-weight: 600; }
.stButton > button[kind="primary"] { background: var(--sa-accent); border-color: var(--sa-accent); }
div[data-testid="stForm"] {
  border: 1px solid var(--sa-border); border-radius: 14px;
  padding: 1.1rem; background: var(--sa-surface-2);
}
div[data-testid="stVerticalBlockBorderWrapper"] { border-color: var(--sa-border); }
footer { visibility: hidden; }
</style>
"""


def inject() -> None:
    st.markdown(CSS, unsafe_allow_html=True)
