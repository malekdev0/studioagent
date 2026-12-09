# StudioAgent

Automated business discovery and potential-client research for a solo software developer.

StudioAgent finds real businesses worldwide from public data, stores them in a local
SQLite database, detects opportunities by rule, and scores leads. It is a research and
lead-management tool. Outreach is explicit and user-driven: **nothing is ever sent
automatically.** Email goes out over your own SMTP account after you tick the businesses
and confirm the batch; Instagram and Facebook cannot be messaged by an app, so those
channels prepare the message and open the chat for you to paste and send.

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
- Rate limiting, bounded result sizes, retries with exponential backoff **and automatic
  failover between public Overpass instances**, per-job error isolation, recovery of jobs
  interrupted by a crash, and automatic requeueing of jobs that exhausted their attempts
  so a temporary outage cannot blacklist a search forever.
- Professional dark Streamlit dashboard with three pages: **Autopilot** (start button, live progress, statistics, settings), **Database** (every discovered business with filters and clickable websites) and **Opportunities** (businesses with no website or no mobile-ready one).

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
- Selecting a business on **Database** or **Opportunities** shows its latest inspection summary and the evidence behind every finding.
- The **Database** table has a clickable website column and a "Website check" column, so the strong and the weak records are visible at a glance.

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

### Phase 5 — one-button autopilot loop

- A single **Start autopilot** button at the top of the **Autopilot** page runs the whole
  pipeline back to back: discovery → website inspection → opportunity scoring. It starts
  the first loop immediately and repeats it on the configured interval until **Stop**.
- Each stage reads the stored settings when it runs, so a change in the dashboard applies
  to the next loop without restarting anything.
- Pause keeps the schedule and the next loop time; work already in progress finishes.
  A second loop is refused while one is running instead of stacking up.
- The sidebar has no manual step buttons: it holds the search-time choice, Start/Stop, a
  live percentage of the running loop, and the result counts. Every page is a view of what
  the loop produced.
- **Search time per loop** is chosen at the top of the sidebar: 2, 5, 10 or 30 minutes.
  Discovery keeps claiming and fetching search batches for that whole window, then the
  loop inspects the new websites and scores the leads. The same choice is editable in
  **Autopilot → Settings**.
- The Start/Stop control and the state badge refresh themselves every few seconds, so
  the label always matches reality: **Running** while a loop is working, **Waiting** with
  the next loop time once its search and follow-up steps are done, and **Stopped** when
  the autopilot is off.
- The **Autopilot** page opens on a **Progress** tab that refreshes itself every two
  seconds: overall percentage, the current step, per-step done/total counts, elapsed time
  and the latest activity (for example “Fetched 3 of 12 searches” or “Stored 8 of 20
  inspections”). The finished loop appears in the same panel the moment it ends, and a
  running loop never reports 100% — it shows 99% until the last step's commit is done, so a
  finishing loop no longer looks stuck. A step that reports nothing for two minutes gets a
  note saying what it is probably waiting for.
- A **Filters** page hides whole business categories: filtered categories are never
  planned, claimed, inspected or scored, and their businesses are left out of every list
  and count without being deleted.
- Every loop is stored in `scheduler_runs` with its trigger (scheduled or manual), status,
  per-step counts, summary and error, so monitoring survives dashboard reloads.
- A step that fails is recorded in the loop summary and the remaining steps still run:
  one broken website or an Overpass outage never silently stops automation. The loop is
  only marked failed when every step failed.
- Runs left open by a crash or a hard stop are marked `interrupted` the next time the
  autopilot starts, instead of appearing to run forever.
- The sidebar replaces the old click-through workflow with live results — businesses,
  websites checked, opportunities and hot leads — and the loop interval is saved in the
  **Settings** tab of the Autopilot page.
- Discovery works more per loop: it claims batch after batch (12 jobs per batch, 4 running
  at once by default, configurable up to 50 jobs and 12 concurrent requests) for the whole
  chosen search window instead of stopping after one small batch.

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

## First run

1. Open **Database** and expand **Hide business categories** if you want to leave out whole industries.
2. Open **Autopilot → Settings**, check the countries and industries, then save.
3. Press **Start autopilot** at the top of the **Autopilot** page.

The engine plans search jobs for the configured countries, queries OpenStreetMap, stores
real businesses and schedules each completed area for a later revisit (default: 7 days)
so it keeps expanding to new areas instead of re-fetching the same records.

Discovery is intentionally incremental: a full country is never downloaded in one request.
The queue and its failures are visible in the **Queue** tab, and the running loop reports
itself live on **Autopilot → Progress**.

---

## Where your data lives (and why a redeploy no longer empties it)

The working database is `data/studioagent.db` (git-ignored). On your own machine that
file is all you need. Streamlit Community Cloud, however, rebuilds the container from
the GitHub repository on every restart, so anything written at runtime disappears —
that is why the database used to reset.

StudioAgent now writes a snapshot after every autopilot step, every lead edit and every
settings save:

- **Local copy:** `data/backups/studioagent-latest.db.gz`
- **Repository copy:** `data/backup/studioagent-latest.db.gz`, committed by the app
  through the GitHub contents API, so the next container starts from a checkout that
  already contains it.

On startup the app restores that snapshot into an empty database, or merges it into an
existing one. Merging never creates duplicates: businesses are matched by source record
(`source` + `source_id`) and by normalised identity, manual lead data on the existing
row wins, inspections/scores/activities are matched on their timestamps, and the
discovery queue keeps the schedule it already has. The merge is idempotent, so starting
autopilot after a restart updates known businesses instead of adding them again.

### Enable the repository copy on Streamlit Cloud

1. GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained
   tokens → Generate new token**.
2. Repository access: only the StudioAgent repository (private is fine — the token
   grants access to it). Permissions: **Contents → Read and write**.
3. Streamlit Cloud → your app → **Settings → Secrets**:

   ```toml
   GITHUB_TOKEN = "github_pat_..."
   GITHUB_REPO = "malekdev0/studioagent"   # optional; this is the default
   ```

4. Save. The app restarts, restores the saved copy, and keeps saving after every change.

The snapshot is committed to its own branch, `studioagent-data`, which the app creates on
the first upload. This is on purpose: a commit to `main` would make Streamlit Cloud
redeploy on every save. Optional variables: `GITHUB_BACKUP_PATH` (default
`data/backup/studioagent-latest.db.gz`) and `GITHUB_BRANCH` (default
`studioagent-data`). Locally the same names work as environment variables; without
`GITHUB_TOKEN` the app only keeps the local snapshot, which a container rebuild removes.

### Manual backup and restore

**Database → Data safety & backup** shows the last save and the sync state, saves a
snapshot on demand, downloads the `.db.gz` file, and merges a downloaded backup back in.
Merging is safe to repeat, so an old backup can always be imported on top of live data.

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
- **Politeness and resilience.** At least `Seconds between requests` (default 2 s) between
  Overpass calls, a descriptive User-Agent and a hard result cap per job. The public
  servers regularly answer `502 at capacity`; a request therefore fails over to the next
  configured instance and the whole list is retried with exponential backoff, honouring
  `Retry-After`. Jobs that still fail are retried with backoff up to `Max attempts`, and a
  bounded number of exhausted jobs is requeued on every cycle, so the autopilot keeps
  searching after an outage instead of sitting on a dead queue. The primary and fallback
  endpoints are listed in **Discovery → Configuration**.
- **Self-explaining zero results.** When a loop stores nothing, its summary names the
  first real failure (for example the Overpass host and its HTTP status), and
  **Discovery → Queue → Failures** shows the error recorded on every failed job.

### Data source and attribution

OpenStreetMap data, queried through the public Overpass API
(`https://overpass-api.de/api/interpreter` with automatic failover to other public
instances), © OpenStreetMap contributors, available under the ODbL. Every stored record keeps `source` and `source_id` (e.g. `openstreetmap` /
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
  tasks.py                 the full loop plus the discovery, inspection and scoring steps
  progress.py              live progress of the running loop (in-memory, thread-safe)
  monitoring.py            run history persistence and queries
dashboard/                 styles, components, pages
  cache.py                 short-lived cached reads (counts, facets, snapshots)
  details.py               shared business detail panel and lead controls
  gaps.py                  web-presence gap rules for Opportunities
  filters.py               shared business category filter for every query
  styles.py                theme; injected once per session
  pages/                   Autopilot, Database, Opportunities, Outreach
services/                  logging, persistence and outreach
  persistence.py           snapshots, local backup, GitHub copy, safe merge
  outreach.py              channel priority, templates, SMTP sending, message log
leads/contacts.py          contact normalisation, page extraction, chat links
tests/                     pytest suite (no live network)
data/                      SQLite database (git-ignored) and local snapshots
logs/                      rotating logs (git-ignored)
```

Configuration is validated by Pydantic and stored in the `user_settings` table, so it
survives restarts and is shared by any process using the same database file.

## Tests

```bash
python -m pytest
```

144 tests cover: database round-trips and constraints, schema upgrades, settings
persistence and validation, duplicate rules, queue planning/claiming/backoff/recovery,
Overpass parsing and retry behaviour with mocked HTTP, engine cycles including
malformed records and per-job failure isolation, robots.txt parsing rules, rule-based
feature detection, the inspection pipeline (blocked sites, HTTP and transport errors,
invalid and non-HTML URLs, broken links), inspection selection/lifecycle/stats, every
opportunity rule and its category scoping, score bounds, capping, explanations and status
adjustments, analysis selection, idempotency, score history, batch limits and stats, and
lead management: status validation and history, favourite toggling, tag parsing,
de-duplication and whole-tag filtering, private notes, activity ordering, and proof that
re-discovery and duplicate matching never overwrite manual data, and the autopilot loop:
start/pause/resume/stop state, interval scheduling, manual runs, failure recording, the
busy-task guard, interrupted-run recovery, monitoring queries, loop settings, and the
full loop running every step, continuing past a failed step and failing only when all
steps fail, the live loop progress tracker (percentages, per-step counts, failure states,
reset), and the business category filter (planning, job claims, discovery fetches, scoring
stats and list queries). The scheduler tests inject their tasks, so no interval ever waits
and no network is touched.
Tests never use the network: HTTP is mocked with `httpx.MockTransport`.

## Compliance notes

- Outreach is never automatic: the user ticks each business, reviews the batch and
  confirms it. Instagram and Facebook are copy-and-open only, because Meta forbids
  unsolicited messages from apps; email uses the user's own SMTP account.
- Every message attempt is logged, and a contacted business is skipped until the user
  allows a re-contact window, so nobody is messaged twice by accident.
- Only public business listing data is collected; nulls are stored as null, never invented.
- Source attribution is kept on every record.
- Rate limits and result caps are enforced; 429/5xx responses are backed off.
- Website inspection respects `robots.txt` (including `Crawl-delay`), reads at most two
  pages per site and never submits forms or messages.
- No AI service, API key or paid provider is used anywhere: detection is rule-based.

## Running the whole loop with one click

1. Choose **Search each loop for** (2, 5, 10 or 30 minutes) in **Autopilot → Settings**,
   then press **Start autopilot** at the top of the page. The **Repeat automatically**
   checkbox next to the button decides whether the loop schedules itself: leave it on and
   the loop repeats on its interval; turn it off and the button becomes **Run one loop**,
   which runs the loop exactly once and stops. While repetition is off the loop settings
   are greyed out (disabled), so a manual run can never disagree with a stored schedule;
   unchecking it while autopilot is running stops the remaining scheduled loops, and a run
   already in progress finishes on its own.
2. The first loop starts immediately: discovery searches for the chosen window, then
   website inspection, then lead scoring. Each finished loop is recorded and the next one
   starts after the interval. The default interval is 20 minutes and both settings live in
   **Autopilot → Settings**.
3. **Pause** stops new loops but keeps the schedule; **Resume** continues it; **Stop**
   ends the loop entirely.

The sidebar shows the live results the loop produces — businesses stored, websites
checked, opportunities and hot leads — so you do not have to open each page to see
progress. **Autopilot → Progress** follows the loop while it runs: the overall percentage,
which step is active, how many items that step has finished out of its batch, and the
latest activity line. The **Run log** tab lists every loop newest first with its trigger,
status, duration and per-step summary, plus the error text for failures and interrupted
runs. Monitoring is stored in the local database, so it is not lost when the page reloads.

## Hiding business categories

1. Open **Database** and expand **Hide business categories**.
2. Select the categories you do not work with under **Categories to hide**.
3. Press **Save category filter**.

The filter is stored with the other settings and applies everywhere: discovery stops
planning those categories, queued searches for them stay parked, website inspection and
lead scoring skip them, and their businesses disappear from the Autopilot statistics, the
Database table and the Opportunities list. Nothing is deleted, so clearing the filter
brings the stored businesses back.

## Reading the inspection results

Websites are inspected as the second step of each loop. Sites are picked up in order:
businesses whose website has never been inspected first, then the oldest results.
**Websites → Results** lists one row per business with the flags, broken-link count and
the evidence behind every finding. A successful site is revisited after 30 days, a failed
one after 24 hours; the limits live in **Inspection settings**.

## Prioritising leads

Lead scoring is the last step of each loop. Only leads that are new, changed or freshly
inspected are analysed, so a loop does not redo work. On **Opportunities → Scored leads**
sort and filter the table, then select a row to see the full score breakdown and the
evidence for every detected need.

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

## Outreach (email, Instagram, Facebook)

Open **Outreach**. Setup lives in its **Setup** tab, the batch in **Queue**, and every
message ever attempted in **History**.

1. **Setup → Your identity**: your name, email address, Instagram handle and Facebook page.
   These fill the templates. Each field saves itself when you leave it — there is no Save
   button and no need to re-enter them: the values live in the stored settings and come
   back with the database copy after a restart or redeploy.
2. **Setup → Channel priority**: reorder Instagram, Email and Facebook with the arrows. The
   first channel a business actually published is the one used. A business with no
   published contact is shown as *No contact* and is never guessed or skipped silently.
3. **Setup → Email sending**: SMTP host, port, username and the password or key your
   provider gives you. Anything that speaks plain SMTP works — the app does not care whose
   server it is. Set a daily limit, a gap between sends, and a re-contact window (0 means
   never message the same business twice). `STUDIOAGENT_SMTP_PASSWORD` overrides the stored
   password, so on Streamlit Cloud it can live in Secrets instead of the database.

   Where the values come from, for the common mailboxes:

   | Mailbox | Host | Port | Connection | Password |
   | --- | --- | --- | --- | --- |
   | Gmail / Google Workspace | `smtp.gmail.com` | 465 | SSL | App password (needs 2-Step Verification; unavailable on some managed accounts) |
   | Outlook / Microsoft 365 | `smtp.office365.com` | 587 | STARTTLS | Account password; Microsoft is turning Basic auth off at the end of 2026, so prefer a relay below |
   | Zoho Mail | `smtp.zoho.com` | 465 | SSL | App-specific password |
   | Fastmail | `smtp.fastmail.com` | 465 | SSL | App password |
   | Your own domain host (Hostinger, Namecheap, …) | the host's `smtp.` address | 465 | SSL | Mailbox password |
   | Brevo (free: 300 emails/day) | `smtp-relay.brevo.com` | 587 | STARTTLS | SMTP key from *SMTP & API → SMTP* |
   | SMTP2GO (free: 1,000 emails/month) | `mail.smtp2go.com` | 2525 | STARTTLS | SMTP user + password from *Sending → SMTP Users* |
   | Resend (free: 3,000 emails/month) | `smtp.resend.com` | 465 | SSL | Username `resend`, password = API key (needs a verified domain to mail real businesses) |

   **No app passwords on your Google account?** Do not use Gmail. The relay services in the
   last three rows hand you a normal username and a generated SMTP key, no app-password
   screen and no 2-Step Verification requirement, and they keep your own mailbox out of the
   sending path. Brevo and SMTP2GO both start with a single verified sender address, so you
   can send before owning a domain: verify your own email there, put it in **Your email
   address** above, and the relay sends on your behalf. Their free tiers are well above the
   app's default 20-emails-a-day limit.

   On Streamlit Community Cloud the password is safest as a secret: **Manage app →
   Settings → Secrets** and add

   ```toml
   STUDIOAGENT_SMTP_PASSWORD = "the 16-character app password"
   ```

   then save (the app reboots) and leave the **SMTP password** field in the app empty.
   A Gmail app password is created at <https://myaccount.google.com/apppasswords>; it needs
   2-Step Verification on, and it is not the normal Google password. If that page says app
   passwords are unavailable for your account (managed, school or organization accounts
   often do), use a relay from the table: its SMTP key goes in the same secret.
4. **Setup → Message templates**: subject and body with `{business}`, `{city}`,
   `{industry}`, `{my_name}`. A preview of a real stored business updates as you save, and
   once SMTP is configured a **Send a test email to myself** button proves it end to end.
5. **Queue**: filter by search, country, industry, lead status and **Contacted** state.
   Tick businesses individually, **Select all N matching** (the whole filtered set, not just
   the visible rows), or **Clear selection**. Selections survive further filtering.
6. Review the batch summary, tick **I checked these businesses**, then **Send N emails**.
   Instagram and Facebook selections appear under **Copy & send yourself** with the filled
   message in a box: use its copy icon, open the chat link, paste and send, then press
   **Mark as contacted**.

Every sent or copied message writes a row in the outreach log, sets **Contacted** on the
business and advances a new lead's status to `Contacted`. The Database table shows a
**Contacted** column (channel + date) and has a matching filter, so a business you already
messaged is never picked up by accident.

## Known limits

- The scheduler lives inside the Streamlit process: it runs while StudioAgent is open and
  stops when the dashboard is closed. There is no system service or cloud worker, so leave
  the app running on the machine that does the research.
- Overpass offers no result pagination, so incremental coverage comes from expanding into
  new areas, industries and smaller subdivisions, plus a long revisit interval.
- If every Overpass instance is rate limited or down, the job fails visibly, is retried
  with backoff on the next loop, and is requeued automatically after it runs out of
  attempts; other jobs continue.
- Inspection reads HTML only: JavaScript-rendered menus and widgets are not executed, so a
  feature built entirely client-side can be missed. Findings are signals, not verdicts.
- Sites that block automated clients (403, challenge pages) are recorded as errors rather
  than worked around; nothing bypasses anti-bot protection.
- Scores are deterministic rule sums. They do not learn from outcomes and do not predict
  buying intent; treat them as a queue order, not a forecast.
- Most OpenStreetMap records publish no email, Instagram handle or Facebook page. Contact
  details are captured from OSM tags and from the business's own website during
  inspection; when none exists the business shows *No contact* rather than an invented
  address.
- Instagram and Facebook cannot be sent by an app: Meta only allows replies inside an
  existing conversation. Those channels therefore prepare the message and open the chat;
  sending them automatically would require an approved Meta app and a business account.
