AI GATEWAY V1 - CLIENT USAGE ANALYTICS
====================================

Install with Gateway stopped. Back up gateway/main.py and gateway/telemetry.py
outside the project. Merge the included gateway and tests directories into
existing project, replacing those two files only. No schema changes, new
packages or environment changes are needed. No LLM or embedding calls are made
by the new endpoint. Existing /v1/usage and /v1/optimisation are unchanged
(the latter still calls an LLM; do not use it for zero-inference analytics).

Offline testing (Windows CMD, project root, activated venv):
set DATABASE_URL=
set REDIS_URL=
set MODELS_JSON=
set CONCURRENCY_DATABASE_URL=
set APP_ENV=development
set SEMANTIC_CACHE=0
set SEMANTIC_CACHE_REUSE=0
set EMBEDDING_FREE_CONFIRMED=0
set SIMULATE_GROQ_FAILURE=0
python -m py_compile gateway\main.py gateway\analytics.py gateway\telemetry.py tests\test_client_analytics.py
python -m pytest -q tests\test_client_analytics.py
python -m pytest -q
python -m scripts.verify_concurrency --sqlite

19 new tests passed; 188 tests passed in the reconstructed uploaded source
suite (169 old + 19 new); all seven SQLite concurrency checks passed.
The user's previous full baseline was 181; expect 200 on the laptop if the
additional 12 tests are still collected. Static frontend was not uploaded;
a minimal index placeholder was used solely for local regression tests.
No live PostgreSQL or Redis analytics verification was performed here.

API after offline verification and restart using normal .env:
GET /v1/analytics/usage (default seven UTC calendar days including today)
GET /v1/analytics/usage?days=1 (today)
GET /v1/analytics/usage?days=31 (31 calendar days)
GET /v1/analytics/usage?start=2026-12-01&end=2026-12-14
GET /v1/analytics/usage?days=7&compare=false

Use an application bearer key. No app_id parameter is needed or accepted as
an ownership selector; ownership derives only from authenticated key.
Custom ranges have inclusive start and exclusive end, both YYYY-MM-DD, UTC.
Either supply days (1..31) or both dates. The end may be tomorrow UTC but
not later. The preceding equal-calendar-length period is included by default.
Current UTC day is partial and workloads can differ. A calendar-month view
uses start of month and start of following month, only when the end is not
later than tomorrow; for month-to-date use days or explicit end tomorrow.

Example Windows CMD, with existing GATEWAY_KEY set privately:
curl -s -H "Authorization: Bearer %GATEWAY_KEY%" "http://127.0.0.1:8000/v1/analytics/usage?days=1&compare=false" > analytics_today.json
python -m json.tool analytics_today.json

Summary, daily series, model/provider attempt breakdown, managed prompt
version/fingerprint breakdown, previous period and current quota snapshot.
Percentiles are nearest rank on successful samples; success rate is successful
requests / completed (success+failed) requests, excluding pending rows.
First output measurements are Gateway-side and successful streams only.
Multiple attempts/cross-model attempts are proxies for fallback activity,
not a record of skipped cooldown models. Cache hit rate covers known
non-bypass cache states including lookup errors; historical cache hits still
appear in total cache hits. No inference token savings inferred from cache hits.

Successful attempt tokens are split into demo, non-demo reported, non-demo
estimated. Failed/unsettled consumption is unknown, not zero usage. Accounting
fields contain known subtotals and known/unknown attempt counts. Historical
nulls remain null; no data backfill. Released reservations are not monetary
savings. Price estimates only use existing configured price values for
successful non-demo attempts, not billed costs. Current quota counters may
include prior or in-flight reservations and need not equal historical totals.

Only persisted requests are covered. Pre-admission rejection and transport
completion/disconnect events live in logs and are not included in historical
report rates. Attempts are attributed to parent request creation day, not
individual reservation or settlement windows. Multi-query reads are not
transactionally frozen snapshots under PostgreSQL READ COMMITTED. Repeated
analytics reads may see changing data. Authentication updates key last_used
as before; no inference quota change is made.

Bounds: up to 31 UTC days, 5000 requests and 20000 attempts per period;
exceeding a row cap returns HTTP 400 rather than silently truncating. Queries
filter requests by authenticated app and date, fetch attempts in batches of
500 IDs, and aggregate in Python. These are bounded, exact calculations over
selected records, not preaggregated or load-tested production OLAP. No dedicated
analytics rate limiter, scheduled jobs, report persistence, recommendations or
UI are added in this milestone. Those are subsequent tasks. No extra paid
services are required, but cloud reads consume existing free-tier resources.
