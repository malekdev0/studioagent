"""Dashboard styling for StudioAgent.

Design rules, chosen so the page never feels laggy:

* No web-font downloads: the system font stack renders instantly.
* All motion is either a one-off CSS transition (hover, focus, width) or a
  compositor-only opacity/transform pulse on a single small dot. There are no
  perpetual background animations, blurs or repaints while the app idles.
* The stylesheet is injected once per session, not on every rerun.
"""

from __future__ import annotations

import streamlit as st

CSS = """
<style>
:root {
  --sa-bg: #070b11;
  --sa-bg-soft: #0a1018;
  --sa-surface: #101a26;
  --sa-surface-2: #0c141d;
  --sa-border: #1b2a3b;
  --sa-border-strong: #26394f;
  --sa-text: #e8eff7;
  --sa-muted: #93a3b5;
  --sa-dim: #6d7d91;
  --sa-accent: #7c8cff;
  --sa-accent-2: #38e0c8;
  --sa-accent-3: #b388ff;
  --sa-radius: 14px;
  --sa-shadow: 0 18px 40px -28px rgba(0, 0, 0, 0.9);
}

html, body, [class*="css"] {
  font-family: "Inter", "Segoe UI Variable", "Segoe UI", system-ui, -apple-system,
    "Helvetica Neue", Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
}

.stApp {
  background:
    radial-gradient(900px 520px at 12% -10%, rgba(124, 140, 255, 0.13), transparent 62%),
    radial-gradient(700px 460px at 92% 0%, rgba(56, 224, 200, 0.07), transparent 60%),
    linear-gradient(180deg, #080d14 0%, var(--sa-bg) 55%);
  color: var(--sa-text);
}

header[data-testid="stHeader"] { background: transparent; }

.block-container {
  padding-top: 2.3rem;
  padding-bottom: 3.5rem;
  max-width: 1400px;
}

::selection { background: rgba(124, 140, 255, 0.35); }

/* ---------------------------------------------------------------- sidebar */
section[data-testid="stSidebar"] {
  background: linear-gradient(180deg, #0a121b 0%, #080e15 100%);
  border-right: 1px solid var(--sa-border);
}
section[data-testid="stSidebar"] .block-container { padding-top: 1.3rem; }

.sa-brand { display: flex; align-items: center; gap: 0.7rem; margin-bottom: 0.25rem; }
.sa-brand-mark {
  width: 36px; height: 36px; border-radius: 11px;
  background: linear-gradient(140deg, #7c8cff 0%, #b388ff 52%, #38e0c8 100%);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35),
              0 6px 18px -10px rgba(124, 140, 255, 0.9);
  display: flex; align-items: center; justify-content: center;
  color: #05070b; font-weight: 800; font-size: 0.95rem; letter-spacing: -0.02em;
}
.sa-brand-name {
  font-size: 1.04rem; font-weight: 700; letter-spacing: -0.015em;
  background: linear-gradient(92deg, #f4f8fd 20%, #b9c4ff 90%);
  -webkit-background-clip: text; background-clip: text; color: transparent;
}
.sa-brand-sub {
  font-size: 0.66rem; color: #5d6c80; letter-spacing: 0.16em;
  text-transform: uppercase; margin-top: 0.1rem;
}
.sa-sidebar-foot {
  font-size: 0.72rem; color: #5b6a7d; line-height: 1.55;
  margin-top: 1.2rem; padding-top: 0.8rem; border-top: 1px solid #121c27;
}
.sa-nav-label {
  font-size: 0.66rem; color: #5d6c80; letter-spacing: 0.16em;
  text-transform: uppercase; margin: 1.15rem 0 0.45rem;
}

/* Sidebar navigation as quiet pills */
section[data-testid="stSidebar"] div[role="radiogroup"] { gap: 0.15rem; }
section[data-testid="stSidebar"] div[role="radiogroup"] label {
  border-radius: 10px;
  padding: 0.5rem 0.65rem;
  border: 1px solid transparent;
  transition: background-color 140ms ease, border-color 140ms ease,
              color 140ms ease, transform 140ms ease;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label:hover {
  background: #0f1a26; border-color: #1b2a3b; transform: translateX(2px);
}
section[data-testid="stSidebar"] div[role="radiogroup"] label:has(input:checked) {
  background: linear-gradient(90deg, rgba(124, 140, 255, 0.18), rgba(56, 224, 200, 0.05));
  border-color: rgba(124, 140, 255, 0.45);
}
section[data-testid="stSidebar"] div[role="radiogroup"] label:has(input:checked) p {
  color: #eef2ff; font-weight: 600;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label p {
  font-size: 0.95rem; margin: 0;
}
section[data-testid="stSidebar"] div[role="radiogroup"] label {
  cursor: pointer; width: 100%;
}

/* --------------------------------------------------------------- headings */
.sa-page-head {
  margin-bottom: 1.55rem;
  padding-bottom: 1rem;
  border-bottom: 1px solid #131e2a;
}
.sa-page-title {
  font-size: 1.95rem; font-weight: 700; letter-spacing: -0.028em;
  background: linear-gradient(94deg, #f7faff 0%, #c9d3ff 55%, #8fe7db 100%);
  -webkit-background-clip: text; background-clip: text; color: transparent;
}
.sa-page-sub {
  color: var(--sa-muted); font-size: 0.92rem; margin-top: 0.35rem;
  max-width: 920px; line-height: 1.55;
}

.sa-section { margin: 1.8rem 0 0.7rem; display: flex; flex-direction: column; gap: 0.12rem; }
.sa-section-title {
  font-size: 1.03rem; font-weight: 600; color: var(--sa-text);
  letter-spacing: -0.01em; position: relative; padding-left: 0.7rem;
}
.sa-section-title::before {
  content: ""; position: absolute; left: 0; top: 0.25em; bottom: 0.25em;
  width: 3px; border-radius: 3px;
  background: linear-gradient(180deg, var(--sa-accent), var(--sa-accent-2));
}
.sa-section-sub { font-size: 0.8rem; color: #7d8b9d; padding-left: 0.7rem; }

/* ----------------------------------------------------------- metric cards */
.sa-card {
  position: relative;
  background: linear-gradient(170deg, #111c29 0%, #0c141d 100%);
  border: 1px solid var(--sa-border);
  border-radius: var(--sa-radius);
  padding: 1rem 1.05rem;
  min-height: 108px;
  box-shadow: var(--sa-shadow);
  overflow: hidden;
  transition: transform 160ms ease, border-color 160ms ease, box-shadow 160ms ease;
}
.sa-card::before {
  content: ""; position: absolute; inset: 0 0 auto 0; height: 1px;
  background: linear-gradient(90deg, transparent, rgba(124, 140, 255, 0.65), transparent);
}
.sa-card:hover {
  transform: translateY(-2px);
  border-color: var(--sa-border-strong);
  box-shadow: 0 24px 46px -30px rgba(124, 140, 255, 0.55);
}
.sa-card-label {
  font-size: 0.7rem; letter-spacing: 0.1em; text-transform: uppercase;
  color: #8290a3;
}
.sa-card-value {
  font-size: 1.9rem; font-weight: 700; color: #f3f7fc;
  line-height: 1.12; margin-top: 0.34rem; letter-spacing: -0.03em;
}
.sa-card-hint { font-size: 0.75rem; color: #6f7d8f; margin-top: 0.3rem; }

/* ----------------------------------------------------------------- pills */
.sa-pill {
  display: inline-flex; align-items: center; gap: 0.34rem;
  border-radius: 999px; padding: 0.12rem 0.6rem;
  font-size: 0.7rem; font-weight: 600; letter-spacing: 0.015em;
  border: 1px solid transparent;
}
.sa-pill-neutral { background: #17222f; color: #a3b3c6; border-color: #1f2d3d; }
.sa-pill-green { background: rgba(52, 211, 153, 0.13); color: #4ade9f; border-color: rgba(52, 211, 153, 0.28); }
.sa-pill-amber { background: rgba(251, 191, 36, 0.13); color: #fbbf24; border-color: rgba(251, 191, 36, 0.26); }
.sa-pill-red { background: rgba(248, 113, 113, 0.13); color: #f87171; border-color: rgba(248, 113, 113, 0.26); }
.sa-pill-accent { background: rgba(124, 140, 255, 0.16); color: #a9b4ff; border-color: rgba(124, 140, 255, 0.3); }

/* Tiny live indicator: opacity/scale only, so it stays on the compositor. */
.sa-live-dot {
  width: 7px; height: 7px; border-radius: 50%; background: #4ade9f;
  box-shadow: 0 0 8px rgba(74, 222, 159, 0.9);
  animation: sa-pulse 1.8s ease-in-out infinite;
}
@keyframes sa-pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.45; transform: scale(0.82); }
}

/* ------------------------------------------------------------------ misc */
.sa-empty {
  border: 1px dashed #223044; border-radius: var(--sa-radius);
  padding: 1.5rem; color: var(--sa-muted);
  background: linear-gradient(180deg, #0d1620, #0a121a);
  margin: 0.6rem 0; font-size: 0.88rem;
}
.sa-empty-title { font-weight: 600; color: #dbe6f2; margin-bottom: 0.3rem; }

.sa-kv {
  display: flex; justify-content: space-between; gap: 1rem;
  padding: 0.4rem 0.35rem; border-bottom: 1px solid #131e2a;
  font-size: 0.87rem; border-radius: 6px;
  transition: background-color 140ms ease;
}
.sa-kv:hover { background: rgba(124, 140, 255, 0.05); }
.sa-kv:last-child { border-bottom: none; }
.sa-kv-key { color: #7d8b9d; }
.sa-kv-value { color: #dbe6f2; text-align: right; word-break: break-word; }

.sa-note {
  font-size: 0.78rem; color: #8695a8;
  background: linear-gradient(90deg, rgba(124, 140, 255, 0.07), rgba(12, 20, 29, 0.4));
  border-left: 2px solid rgba(124, 140, 255, 0.55);
  padding: 0.6rem 0.85rem; border-radius: 6px; margin-top: 1rem;
}

/* ------------------------------------------------------- Streamlit chrome */
div[data-testid="stDataFrame"] {
  border: 1px solid var(--sa-border); border-radius: 12px; overflow: hidden;
}
.stButton > button {
  border-radius: 10px; font-weight: 600; border-color: var(--sa-border-strong);
  transition: transform 130ms ease, border-color 130ms ease,
              background-color 130ms ease, box-shadow 130ms ease;
}
.stButton > button:hover {
  transform: translateY(-1px); border-color: rgba(124, 140, 255, 0.55);
}
.stButton > button[kind="primary"] {
  background: linear-gradient(120deg, #7c8cff 0%, #9a8cff 55%, #38e0c8 130%);
  border: none; color: #06090f;
  box-shadow: 0 12px 26px -18px rgba(124, 140, 255, 0.95);
}
.stButton > button[kind="primary"]:hover {
  box-shadow: 0 16px 32px -16px rgba(124, 140, 255, 0.8);
}
.stButton > button:disabled { opacity: 0.45; transform: none; }

div[data-testid="stForm"] {
  border: 1px solid var(--sa-border); border-radius: var(--sa-radius);
  padding: 1.15rem; background: linear-gradient(180deg, #0e1722, #0b131c);
}

div[data-baseweb="input"], div[data-baseweb="select"] > div,
div[data-baseweb="base-input"] {
  background: #0d1620 !important; border-color: var(--sa-border) !important;
  border-radius: 9px !important;
}
div[data-baseweb="input"]:focus-within, div[data-baseweb="select"] > div:focus-within {
  border-color: rgba(124, 140, 255, 0.7) !important;
  box-shadow: 0 0 0 3px rgba(124, 140, 255, 0.12);
}
span[data-baseweb="tag"] {
  background: rgba(124, 140, 255, 0.16) !important;
  border: 1px solid rgba(124, 140, 255, 0.32); border-radius: 8px !important;
}

button[data-baseweb="tab"] {
  font-weight: 600; color: #8c9bad;
  transition: color 140ms ease;
}
button[data-baseweb="tab"]:hover { color: #dbe6f2; }
button[data-baseweb="tab"][aria-selected="true"] { color: #f3f7fc; }
div[data-baseweb="tab-highlight"] {
  background: linear-gradient(90deg, var(--sa-accent), var(--sa-accent-2));
  height: 2px;
}

div[data-testid="stProgress"] div[role="progressbar"] > div {
  background: linear-gradient(90deg, #7c8cff, #b388ff 55%, #38e0c8);
  border-radius: 999px;
  transition: width 350ms ease;
}
div[data-testid="stProgress"] div[role="progressbar"] {
  background: #131e2a; border-radius: 999px; overflow: hidden;
}

div[data-testid="stExpander"] {
  border: 1px solid var(--sa-border) !important; border-radius: 12px !important;
  background: #0d1620;
}
div[data-testid="stAlert"] { border-radius: 12px; }

/* A live block keeps its old values fully visible until the new ones arrive.
   Without this rule, each timer refresh fades the block to grey and back, so the
   page blinks even when no number changed. */
[data-stale="true"] { opacity: 1 !important; transition: none !important; }
[data-testid="stElementContainer"] { transition: none !important; }
/* No grey shimmer on top of content that is still there while a refresh runs. */
[data-testid="stSkeleton"], [data-testid="stPendingSkeleton"],
[data-testid="stLoadingBlockSkeleton"] { display: none !important; }

/* Live step table: plain HTML, so a refresh never rebuilds a dataframe. */
.sa-table-wrap {
  overflow-x: auto; border: 1px solid var(--sa-border); border-radius: 12px;
}
.sa-table { width: 100%; border-collapse: collapse; font-size: 0.84rem; }
.sa-table th {
  text-align: left; font-weight: 600; color: #8290a3; padding: 0.6rem 0.8rem;
  background: #0d1620; white-space: nowrap;
}
.sa-table td {
  padding: 0.55rem 0.8rem; border-top: 1px solid #131e2a; color: #cbd6e3;
}
.sa-table td.num {
  text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap;
}
.sa-table tbody tr:hover { background: rgba(124, 140, 255, 0.05); }

section[data-testid="stSidebar"] .stButton > button { width: 100%; }

* { scrollbar-width: thin; scrollbar-color: #24344a transparent; }
*::-webkit-scrollbar { width: 9px; height: 9px; }
*::-webkit-scrollbar-thumb { background: #24344a; border-radius: 99px; }
*::-webkit-scrollbar-thumb:hover { background: #31465f; }
*::-webkit-scrollbar-track { background: transparent; }

footer { visibility: hidden; }

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation: none !important;
    transition: none !important;
  }
}
</style>
"""


def inject() -> None:
    """Render the stylesheet on every rerun.

    Streamlit drops elements from the previous run, so skipping this on later
    reruns (a "once per session" guard) left pages unstyled after navigating.
    The string is static and tiny, so re-rendering it costs nothing.
    """
    st.markdown(CSS, unsafe_allow_html=True)
