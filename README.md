# StudioAgent

Automated business discovery and potential-client research for a solo software developer.

StudioAgent finds real businesses worldwide from public data, stores them in a local
SQLite database, detects opportunities by rule, and scores leads. It is a research and
lead-management tool: **it never sends emails, DMs or contact-form messages.** All
outreach stays manual.

---

## Current status: Phases 1–5 complete

### Phase 1 — working foundation

- Local SQLite database with SQLAlchemy models and additive schema upgrades.
- Real automated discovery from OpenStreetMap via the public Overpass API.
- Worldwide geographic subdivision: country → ISO 3166-2 regions, descending to
  country level when a country has no subdivisions in the data.
- Category rotation across 28 business categories (restaurants, dentists, lawyers,
  salons, trades, retail, …).
- Persistent discovery queue: `pending` / `running` / `done` / `failed`, attempts,
  last run, next run, error text, businesses found.
- Duplicate prevention: source record identity plus normalized name/address/city/domain
  rules that never merge different businesses just because names are similar.
- Rate limiting, bounded result sizes, retries with exponential backoff, per-job error
  isolation, recovery of jobs interrupted by a crash.
- Professional dark Streamlit dashboard: Overview, Discovery, Leads.

### Phase 2 — website inspection and feature detection

- Robots.txt-aware inspection of every discovered website (RFC 9309 rules: user-agent
  groups, `Allow`/`Disallow`, `*`/`$` wildcards, longest match, `Crawl-delay`).
- Per-host rate limiting, bounded body size, bounded pages and links per site, timeouts
  and one retry, all configurable from the dashboard.
- Rule-based detection of: HTTPS, mobile readiness, contact page, online booking,
  online ordering, online shop, and broken internal links.
- Every finding stores its evidence (matched text, matching link, HTTP status) in
  `website_inspections.inspection_details`, so nothing is a black box.
- Inspection history is kept per business; the newest result drives the dashboard.
- Websites page: run a batch, filter results, inspect the evidence, tune the settings.
- Lead details on the Leads page show the latest inspection summary.

### Phase 3 — opportunities and lead scoring

- Ten deterministic opportunity rules, each with evidence and a confidence level: no
  website, social profile only, unreachable site, no HTTPS, not mobile-friendly, no contact
  page, broken links, and industry-specific missing booking / ordering / online shop.
- Category-aware: booking is only expected for categories where customers book (dentists,
  salons, hotels, restaurants, …), ordering for food businesses, a shop for retail.
- A 0–100 lead score built only from detected opportunities, contactability, recency and
  the lead's manual status. Every point is written into the stored explanation.
- Configurable priority thresholds (hot / warm / cold / low) and batch size.
- Re-analysis is automatic when a lead's data or its newest inspection changes;
  opportunities are refreshed in place, and scores are only stored again when they change.
- Opportunities page: run analysis, filter scored leads, inspect the full score breakdown
  and the evidence behind each need, review needs across all leads, tune thresholds.
- Lead details show the score and detected opportunities next to the inspection findings.

### Phase 4 — manual lead management

- Seven lead statuses (new, interested, contacted, replied, client, not interested,
  archived), any of which can be set at any time — no forced pipeline order.
- Favourites, a tag filter built from the tags actually in use, and tags/favourite
  columns in the leads table.
- Tags are comma separated, trimmed, lower-cased, de-duplicated, and capped at 20 tags
  of 40 characters per lead, so the filter stays usable.
- One private free-form note per lead, stored only in the local SQLite file; blank input
  clears it.
- Every manual change (status, favourite, tags, note) is appended to the lead's
  `lead_activities` history and shown on the lead as an activity log.
- Discovery can never overwrite manual data: re-fetching a business only writes the
  source-provided fields, and a duplicate match never modifies the existing row at all.

### Phase 5 — continuous background scheduler

- An in-process scheduler (APScheduler) runs discovery cycles and website inspection
  batches on independent intervals. Each task reads the stored settings when it runs, so
  a change in the dashboard applies to the next run without a restart.
- Start, pause, resume and stop from the new **Automation** page. Pausing keeps the
  schedule and the next run times; work already in progress finishes.
- **Run now** queues one immediate run of either batch, and a second request for a batch
  that is already running is refused instead of stacking up.
- Every run is stored in `scheduler_runs` with its trigger (scheduled or manual), status,
  summary, counts and error, so monitoring survives dashboard reloads.
- Runs left open by a crash or a hard stop are marked `interrupted` the next time the
  scheduler starts, instead of appearing to run forever.
- A task that fails is recorded with its error and the schedule keeps running: one bad
  batch never silently stops automation.
- Intervals, per-batch enablement and "run as soon as the scheduler starts" are configured
  and saved in the **Schedule** tab.

Later phases (not built yet, by design):

| Phase | Scope |
| --- | --- |
| 6 | Analytics, CSV export, settings retention |
| 7 | Final verification and delivery |

The database already contains the full schema used so far (`website_inspections`,
`opportunities`, `lead_scores`, `lead_activities`, `scheduler_runs`). New tables and
columns are added additively, so no destructive migration is needed. Nothing on the dashboard shows features that are not
implemented.

---

## Requirements

- Python 3.12+
- Windows 10/11 (also works on macOS/Linux)
- Internet access for discovery
- No paid APIs, no AI subscriptions, no cloud services

## Install and run (Windows)

```bat
cd studioagent
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

The dashboard opens at <http://localhost:8501>. The database is created automatically at
`data/studioagent.db`; logs are written to `logs/studioagent.log`.

## First discovery run

1. Open **Discovery**.
2. Check the country and industry selection in **Configuration** and save.
3. Press **Run discovery cycle**.

The engine plans search jobs for the configured countries, queries OpenStreetMap, stores
real businesses and schedules each completed area for a later revisit (default: 7 days)
so it keeps expanding to new areas instead of re-fetching the same records.

Discovery is intentionally incremental: a full country is never downloaded in one request.
Progress and failures are visible in the **Queue** tab. To keep cycles and inspections
running automatically, start the scheduler on the **Automation** page.

---

## How discovery works

```
DiscoveryEngine.run_cycle()
  ├─ recover_interrupted_jobs()      jobs left "running" by a crash are reset
  ├─ ensure_plan()                   add missing (area × industry) jobs, bounded per cycle
  ├─ claim_due_jobs()                mark due jobs running, snapshot them
  ├─ ThreadPoolExecutor              fetch from the source (network only, bounded concurrency)
  └─ LeadManager.upsert()            normalise, de-duplicate, store, reschedule each job
```

- **Area selection.** Each job targets an ISO 3166-2 area (e.g. `DE-BE`) via
  `area["ISO3166-2"="DE-BE"]`. Countries without subdivisions fall back to the
  country-level area (`area["ISO3166-1"="LI"]`).
- **Category rotation.** Within a country, industries with the fewest planned jobs are
  planned first, so coverage spreads across industries instead of exhausting one.
- **Planning budget.** `Max new jobs planned per cycle` (default 500) caps queue growth;
  the least-covered countries are planned first.
- **Politeness.** At least `Seconds between requests` (default 2 s) between Overpass calls,
  a descriptive User-Agent, a hard result cap per job, and exponential backoff on
  HTTP 429/5xx and network errors. Permanently failing jobs stop after `Max attempts`.

### Data source and attribution

OpenStreetMap data, queried through the public Overpass API
(`https://overpass-api.de/api/interpreter`), © OpenStreetMap contributors, available under
the ODbL. Every stored record keeps `source` and `source_id` (e.g. `openstreetmap` /
`node/691565872`).

The engine does not scrape Google Maps, does not bypass anti-bot protections and does not
collect anything beyond public business listing fields.

## Duplicate detection

A record is matched, in order, by:

1. Identical `(source, source_id)` → update the stored record.
2. Identical normalized name **and** identical normalized address.
3. Identical normalized name **and** identical city (same country when known).
4. Identical normalized name **and** identical website domain, with no contradicting
   city (chain branches in different cities stay separate).

Name normalization strips accents, punctuation and legal suffixes (`Ltd`, `GmbH`, `Sàrl`,
…) but name similarity alone never merges two records. Manually managed lead data
(notes, status) is never overwritten by a later duplicate discovery.

## How website inspection works

```
WebsiteInspectionService.run()
  ├─ select_targets()          never-inspected sites first, then the oldest results
  │                            (ok → revisit after 30 days, error → retry after 24 h)
  ├─ ThreadPoolExecutor        fetch + analyse (network only, bounded concurrency)
  │   ├─ robots.txt            parsed once per host; disallowed pages are skipped
  │   ├─ homepage              GET, capped at 2 MB, HTML only
  │   ├─ contact page          one same-site contact/kontakt/contatti link, if allowed
  │   └─ internal links        HEAD (GET fallback) on a bounded sample to find errors
  └─ WebsiteInspection rows    one row per inspection, with evidence JSON
```

What is checked, and how:

| Finding | Rule |
| --- | --- |
| HTTPS | Final URL scheme after redirects |
| Mobile | `<meta name="viewport">`, `HandheldFriendly`, responsive `@media (max-width)` or a responsive CSS framework |
| Contact page | Same-site link whose path or text matches contact/kontakt/contatti/contacto/… |
| Booking | Booking phrases (`book an appointment`, `Termin buchen`, `prendre rendez-vous`, …) or known booking domains (Calendly, Booksy, OpenTable, …) |
| Ordering | Ordering phrases (`order online`, `online bestellen`, `consegna a domicilio`, …) or delivery platforms (Deliveroo, Just Eat, Wolt, …) |
| Online shop | Cart/checkout phrases or shop platforms (Shopify, WooCommerce, Magento, …) |
| Broken links | Same-site links answering ≥ 400 or failing to connect |

The heuristics are conservative and evidence-based: a `No` means no signal was found in
the pages that were read, and `—` means the check did not run (unreachable or blocked
site). The inspector never submits a form, never follows an external site for checking and
never sends a message.

## How opportunities and scoring work

Every rule reads stored facts only — no network, no AI. A rule fires only when the data
needed to judge it exists, and each finding keeps its evidence:

| Rule | Fires when | Confidence | Weight |
| --- | --- | --- | --- |
| No website | The source lists none | High | 30 |
| Social profile only | The listed site is Facebook, Instagram, Linktree, a directory profile, … | High | 26 |
| Website unreachable | The last inspection could not read the site | Medium | 24 |
| Not mobile-friendly | No viewport and no responsive layout | Medium | 18 |
| No HTTPS | The site only served plain HTTP | High | 14 |
| No online booking | Booking-oriented category, no booking signal | Medium | 14 |
| No online ordering | Food category, no ordering signal | Medium | 14 |
| No online shop | Retail category, no shop signal | Medium | 12 |
| Broken links | At least two checked internal links return an error | Medium | 10 |
| No contact page | No contact link found on the checked pages | Medium | 8 |

A safely blocked site (robots.txt) produces no website-quality findings at all, because
nothing was actually read.

The **score** is a written sum, capped at 100:

```
opportunities  up to 70   sum of the weights above (capped)
contactability up to 20   phone +8, website +6, address +4, city +3
recency        up to  5   discovered within 30 days +5, within 90 days +2
status                     contacted −8, replied −4, not interested −35,
                           client −45, archived −45
```

The priority label comes from configurable thresholds (defaults: hot ≥ 65, warm ≥ 45,
cold ≥ 25, otherwise low). The complete breakdown is stored in `lead_scores.explanation`
and shown in the dashboard. Scores are prioritisation hints from explicit rules, not
predictions of who will buy.

## Project layout

```
app.py                     Streamlit entry point
config/                    settings (Pydantic, stored in DB), countries, categories
database/                  models, connection, additive migrations
discovery/                 engine, persistent queue, source adapters
  sources/base.py          adapter contract + RawBusiness/JobSpec
  sources/openstreetmap.py Overpass adapter (rate limit, retries, parsing)
inspection/                website inspection
  robots.py                robots.txt parsing (groups, wildcards, crawl delay)
  fetcher.py               rate-limited HTTP with body caps and error-as-data
  feature_detector.py      rule-based page feature detection + evidence
  website_checker.py       one-site inspection pipeline
  service.py               batch selection, execution, persistence, queries
opportunities/             needs detection and lead scoring
  rules.py                 opportunity rules, category groups, evidence
  scoring.py               0–100 score, priority tiers, explanation
  engine.py                batch analysis, persistence, dashboard queries
leads/                     normalization and duplicate-aware persistence
  management.py            statuses, favourites, tags, notes, activity history
scheduler/                 continuous background automation
  service.py               start/pause/resume/stop, interval jobs, run recording
  tasks.py                 the discovery-cycle and inspection-batch tasks
  monitoring.py            run history persistence and queries
dashboard/                 styles, components, pages (Overview/Discovery/Automation/
                           Websites/Opportunities/Leads)
services/                  logging
tests/                     pytest suite (no live network)
data/                      SQLite database (git-ignored)
logs/                      rotating logs (git-ignored)
```

Configuration is validated by Pydantic and stored in the `user_settings` table, so it
survives restarts and is shared by any process using the same database file.

## Tests

```bash
python -m pytest
```

116 tests cover: database round-trips and constraints, schema upgrades, settings
persistence and validation, duplicate rules, queue planning/claiming/backoff/recovery,
Overpass parsing and retry behaviour with mocked HTTP, engine cycles including
malformed records and per-job failure isolation, robots.txt parsing rules, rule-based
feature detection, the inspection pipeline (blocked sites, HTTP and transport errors,
invalid and non-HTML URLs, broken links), inspection selection/lifecycle/stats, every
opportunity rule and its category scoping, score bounds, capping, explanations and status
adjustments, analysis selection, idempotency, score history, batch limits and stats, and
lead management: status validation and history, favourite toggling, tag parsing,
de-duplication and whole-tag filtering, private notes, activity ordering, and proof that
re-discovery and duplicate matching never overwrite manual data, and the scheduler:
start/pause/resume/stop state, interval scheduling, manual runs, failure recording, the
busy-task guard, interrupted-run recovery, monitoring queries and schedule settings. The
scheduler tests inject their tasks, so no interval ever waits and no network is touched.
Tests never use the network: HTTP is mocked with `httpx.MockTransport`.

## Compliance notes

- Research tool only: no messaging, no contact-form submission, no automated outreach.
- Only public business listing data is collected; nulls are stored as null, never invented.
- Source attribution is kept on every record.
- Rate limits and result caps are enforced; 429/5xx responses are backed off.
- Website inspection respects `robots.txt` (including `Crawl-delay`), reads at most two
  pages per site and never submits forms or messages.
- No AI service, API key or paid provider is used anywhere: detection is rule-based.

## Automating discovery and inspection

1. Open **Automation**.
2. In **Schedule**, tick the batches you want, set their intervals in minutes and save.
   Leave "Run a batch as soon as the scheduler starts" unticked to wait one interval first.
3. Press **Start scheduler**. The status line shows the state and the next run of each batch.
4. **Pause** stops new runs but keeps the schedule; **Resume** continues it; **Stop** ends
   scheduling entirely. **Run now** queues one immediate batch.

The **Run log** tab lists every run newest first with its trigger, status, duration and
summary, plus the error text for failures and interrupted runs. Monitoring is stored in the
local database, so it is not lost when the page reloads.

## Running an inspection batch

1. Open **Websites**.
2. Check the limits in **Inspection settings** and save.
3. Press **Inspect up to N website(s)**.

Sites are picked up in order: businesses whose website has never been inspected first,
then the oldest results. **Results** lists one row per business with the flags, broken-link
count and the evidence behind every finding. A successful site is revisited after 30 days,
a failed one after 24 hours; **Re-inspect even if recent** overrides both.

## Prioritising leads

1. Open **Opportunities**.
2. Press **Analyse up to N lead(s)**. Only leads that are new, changed or freshly inspected
   are analysed; **Re-analyse every lead** overrides that.
3. Sort and filter the scored table, then select a row to see the full score breakdown and
   the evidence for every detected need.

The **Detected needs** tab groups the same records by rule, for example every business whose
only web presence is a Facebook page. Thresholds live in **Scoring settings**.

## Managing leads

1. Open **Leads** and select a row.
2. In **Manage lead**, choose the status, tick **Favourite**, enter comma separated tags
   and write a private note.
3. Press **Save lead**. The change is committed immediately; the table, filter menus and
   activity history refresh.

Tag rules: trimmed, lower-cased, de-duplicated, up to 20 tags of 40 characters per lead.
The **Tag** filter lists only tags in use, and **Search** also matches tags.

Statuses are `New`, `Interested`, `Contacted`, `Replied`, `Client`, `Not interested` and
`Archived`. Any status can be set at any time. The status is part of the lead score, so a
client or an archived lead is scored lower the next time the analysis runs.

Notes, tags, statuses and favourites live in your local database only. Discovery never
touches these columns: when a source returns a business again, only the source-provided
fields (name, address, phone, website, coordinates, …) are refreshed, and a record
matched as a duplicate under another source is never modified. Every manual change is
appended to the lead's activity history with its UTC timestamp.

## Known limits

- The scheduler lives inside the Streamlit process: it runs while StudioAgent is open and
  stops when the dashboard is closed. There is no system service or cloud worker, so leave
  the app running on the machine that does the research.
- Overpass offers no result pagination, so incremental coverage comes from expanding into
  new areas, industries and smaller subdivisions, plus a long revisit interval.
- If Overpass is rate limited or down, the job fails visibly and is retried with backoff;
  other jobs continue.
- Inspection reads HTML only: JavaScript-rendered menus and widgets are not executed, so a
  feature built entirely client-side can be missed. Findings are signals, not verdicts.
- Sites that block automated clients (403, challenge pages) are recorded as errors rather
  than worked around; nothing bypasses anti-bot protection.
- Scores are deterministic rule sums. They do not learn from outcomes and do not predict
  buying intent; treat them as a queue order, not a forecast.
