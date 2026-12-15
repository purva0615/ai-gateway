AI GATEWAY V1 - SCHEDULED CLIENT REPORTS
======================================

Files to merge (never delete existing folders):
REPLACE gateway/main.py, gateway/db.py, gateway/telemetry.py,
        scripts/verify_concurrency.py, tests/test_observability.py,
        tests/test_budget_notifications.py
ADD     gateway/reports.py, tests/test_scheduled_reports.py,
        migrations/versions/0006_scheduled_reports.py,
        scripts/migrate_scheduled_reports.py
ADD     this README to the project root.

Backup replaced files outside the project first. Stop Gateway before updating.
No new dependencies or mandatory .env changes. Existing database migration
0005_budget_notifications -> 0006_scheduled_reports adds report_settings and
client_reports; does not rewrite old rows. Never use a destructive downgrade
against PostgreSQL. Initial historical migration still uses live metadata;
new migration tolerates pre-existing tables in a fresh installation.

OFFLINE CHECKS (Windows CMD, virtual environment activated)
---------------------------------------------------------
set DATABASE_URL=
set REDIS_URL=
set MODELS_JSON=
set CONCURRENCY_DATABASE_URL=
set APP_ENV=development
set SEMANTIC_CACHE=0
set SEMANTIC_CACHE_REUSE=0
set EMBEDDING_FREE_CONFIRMED=0
set SIMULATE_GROQ_FAILURE=0
python -m py_compile gateway/main.py gateway/db.py gateway/telemetry.py gateway/reports.py scripts/migrate_scheduled_reports.py scripts/verify_concurrency.py migrations/versions/0006_scheduled_reports.py tests/test_scheduled_reports.py
python -m pytest -q tests/test_scheduled_reports.py
python -m pytest -q
python -m scripts.verify_concurrency --sqlite
Expected: 27 new tests, 265 full tests, 10 SQLite integration checks.
The attached package contains no .env, keys, database or compiled files.

LIVE MIGRATION (only after successful offline checks)
----------------------------------------------------
python -m scripts.migrate_scheduled_reports
Expected current revision 0005_budget_notifications; two tables missing.
Confirm verified backup/restore point and correct database/schema.
python -m scripts.migrate_scheduled_reports --apply
python -m scripts.migrate_scheduled_reports
Expected revision 0006_scheduled_reports, both tables present, unique True.
The preview script uses DATABASE_URL if set; otherwise .env, no SQLite fallback.
Reverify with existing temporary direct Neon connection, never share credentials:
python -m scripts.verify_concurrency --postgres --redis
Expected 11 checks, including notification deduplication, scheduled slot and
manual report idempotency, all in isolated temporary schema. Clear afterward:
set CONCURRENCY_DATABASE_URL=

API (application key required; no external inference)
------------------------------------------------------
GET    /v1/reports/settings
PUT    /v1/reports/settings
       {"enabled":true,"frequency":"daily","local_time":"09:00","timezone":"Asia/Kolkata"}
POST   /v1/reports/generate?days=7
POST   /v1/reports/generate?start=2026-12-01&end=2026-12-14
GET    /v1/reports?limit=20
GET    /v1/reports/{report_id}
DELETE /v1/reports/{report_id} (explicit removal of owned report only)

Example CMD on local running Gateway (GATEWAY_KEY is a dedicated test app key):
curl -s -H "Authorization: Bearer %GATEWAY_KEY%" http://127.0.0.1:8000/v1/reports/settings
curl -s -X POST -H "Authorization: Bearer %GATEWAY_KEY%" "http://127.0.0.1:8000/v1/reports/generate?days=7"
curl -s -H "Authorization: Bearer %GATEWAY_KEY%" http://127.0.0.1:8000/v1/reports
curl -s -i -X PUT http://127.0.0.1:8000/v1/reports/settings -H "Authorization: Bearer %GATEWAY_KEY%" -H "Content-Type: application/json" -d "{\"enabled\":true,\"frequency\":\"daily\",\"local_time\":\"09:00\",\"timezone\":\"Asia/Kolkata\"}"
To test timer live, choose a local HH:MM a few minutes in the future for the
existing test app; verify next_run is in UTC and keep Gateway running until due.
Retrieve history and settings again. Restore original disabled settings after.
Do not modify Finance or PulseWatch settings for the test.

SCHEDULING AND REPORT SEMANTICS
-------------------------------
Defaults: disabled, weekly, 09:00 UTC. Settings are per application. All sections
included: analytics (daily/model/provider/prompt breakdowns, performance,
reliability, usage, quota and prior period), recommendations, warning history.
No GUI, external delivery, or section selection in this upgrade.
Daily at selected local time; weekly Monday; fortnightly alternate Mondays
anchored to 1970-01-05; monthly first local calendar day. Local HH:MM is converted
to UTC. Weekly weekday and monthly day are fixed in v1. IANA timezone support
uses OS timezone database; UTC and Asia/Kolkata fixed-offset fallback available
without installing tzdata on Windows. Other unavailable zones are rejected.
Nonexistent DST times are skipped; repeated wall times use first occurrence.
Analytics remains UTC. Daily/weekly/fortnightly report uses last 1/7/14 completed
UTC days as of scheduled slot. Monthly uses the previous completed UTC calendar
month as of the slot: if the local first day is still the previous UTC month,
this can lag an extra month. For India choose 05:30 IST or later for month start
reporting. On-demand analytics uses existing date rules, including current
partial UTC day. Warning history selected by warning creation date; current
quota snapshot is not historical. Report snapshots are immutable. Same manual
app/date range returns existing snapshot; explicitly delete and regenerate to
refresh. Manual and scheduled reports are distinct. No automatic deletion.

Scheduler starts by default with Gateway; REPORT_SCHEDULER_ENABLED=0 disables
automatic generation at process level (manual API still works). Scheduler sleeps
until next due time or settings update in same process. Startup reloads schedules.
One scheduler process is intended for v1. Cross-instance CAS and DB uniqueness
protect duplicate writes, but settings wakeups are process-local; no distributed
scheduler coordination, guaranteed delivery, or durable missed-report recovery.
Slots more than 180 seconds late are skipped, not backfilled. At most 10 due
applications per scan. On scan failure retry after 300 seconds; backlog 60 seconds.
Last run/result describes most recent scheduler attempt: generated, skipped,
report_limit. Other errors logged by exception type. Shutdown wakes and waits
for in-flight scan; network/DB stall can delay shutdown. No idle database polling.

Resource bounds: at most 31 UTC days per period, 5000 requests, 20000 attempts,
64 warning records, 256 KiB serialized report, 60 reports per app. Existing
analytics comparison adds one equal-length prior period. Reject oversized
reports rather than silently truncate. Full history must be explicitly freed by
client deletion; scheduled report then resumes at next slot. No separate
report-specific API rate limiter yet. Storage/compute still counts towards
free-tier limits. No LLM or embedding calls. No actual billed cost inferred.

TEST EVIDENCE
-------------
265 passed, 19 warnings in 23.45s (reconstructed source, placeholder static page).
27 new report tests include actual in-process timer, settings, validation,
UTC ranges, DST (where zone data available), tenant isolation, immutable reports,
manual/scheduled concurrency, storage caps and migration.
10 SQLite integration checks passed. Neon/Upstash execution not performed here.
