AI Gateway v1 — Database I/O optimisation (stage 1)

Purpose
-------
The Windows live diagnostic baseline (2026-12-14) observed 306/360 SQL
cursor executions on the async event-loop thread, with substantial loop lag.
This upgrade offloads blocking synchronous inference-path DB work. It does
not consolidate SQL queries, change providers or increase connection limits.

Install (normal Gateway server stopped)
---------------------------------------
Replace gateway/main.py with the supplied version. Add gateway/db_worker.py
and tests/test_db_worker.py. Merge folders; do not delete existing files.
Save a backup of the previous main.py outside the project or as a .bak file.
Copy this README and the two optional example reports if desired.
No migrations, .env edits or new package installations are required.
AnyIO is already a dependency of the existing FastAPI/Starlette stack.

Design
------
* DBWorker uses an AnyIO capacity limiter of 3 per Gateway instance. This
  caps the offloaded work group, not all DB access (sync endpoints and the
  report scheduler have their own execution paths). The existing PostgreSQL
  SQLAlchemy pool (3 + 2 overflow) remains unchanged.
* A worker function creates, uses, commits/rolls back and closes its own
  Session. No live session is passed across threads. The authenticated
  Application is already detached with fully loaded scalar attributes and
  is read-only in the inference path.
* Quota admission retains the existing asyncio lock, counter transaction,
  reservation records, notification logic and settlement rules. Redis-only
  admission skips its previously empty database transaction.
* Managed prompt lookup, request creation, provider cooldown, reservation,
  settlement, request telemetry and exact/semantic cache operations now run
  off the event loop; Redis and upstream HTTP remain async. The legacy
  optimisation summary and demo admin evaluation persistence are also offloaded.
* In-flight worker calls are shielded from cooperative AnyIO cancellation;
  native task cancellation drains the worker before propagating. This avoids
  releasing the admission lock before its transaction finishes. Uncertain
  provider consumption still retains its reservation. Failure telemetry is
  best effort. Forced process termination and stalled DB operations remain
  limitations; this is not a durable job queue or a new timeout policy.
* Startup/shutdown, existing sync endpoints, scheduler and connection pool
  settings are unchanged. Serialised admission and network round trips can
  still limit throughput. No new guarantee of production capacity is made.

Windows CMD: offline verification
---------------------------------
From the ai-gateway project root, activate the existing virtual environment
if needed: ..\.venv\Scripts\activate.bat

set DATABASE_URL=
set REDIS_URL=
set MODELS_JSON=
set CONCURRENCY_DATABASE_URL=
set CLOUD_PERFORMANCE_REDIS_URL=
set APP_ENV=development
set SEMANTIC_CACHE=0
set SEMANTIC_CACHE_REUSE=0
set EMBEDDING_FREE_CONFIRMED=0
set SIMULATE_GROQ_FAILURE=0

python -m py_compile gateway\main.py gateway\db_worker.py tests\test_db_worker.py
python -m pytest -q tests/test_db_worker.py
python -m pytest -q
python -m scripts.verify_concurrency --sqlite
python -m scripts.cloud_performance_probe --offline --samples 4 --output cloud_optimised_offline.json
python -m scripts.performance_probe --samples 12 --concurrency 4 --output performance_optimised_local.json

Expected: 6 new tests, 296 total tests, 10 SQLite checks, both reports passed.
The cloud offline runner uses SQLite and an in-memory Redis double, not live
cloud infrastructure. Check SQL cursor execution on the event loop: samples
should be zero in each measured inference phase. Timings vary by machine.
The local probe should verify cancellation after first SSE chunk, reservation
retention, normal SSE completion and post-disconnect recovery.

Live acceptance: only after offline success and confirmed free allowances
--------------------------------------------------------------------------
Keep the normal Gateway stopped. Preserve cloud_diagnostic_report.json.
Use the same direct Neon URL and existing Upstash configuration as baseline.

set /p "CONCURRENCY_DATABASE_URL=Paste direct Neon connection string: "
python -m scripts.cloud_performance_probe --cloud --confirm-free --samples 6 --output cloud_optimised_report.json
set CONCURRENCY_DATABASE_URL=
set CLOUD_PERFORMANCE_REDIS_URL=

Do not share credentials. Upload cloud_optimised_report.json even if failed.
Do not retry automatically. 18 measured requests, 23 maximum inference
submissions, 32 maximum logical Redis EVAL calls, 0 external LLM calls.
Live PostgreSQL + Redis concurrency verification should also be repeated
before production acceptance, separately with confirmed free allowance.

Acceptance measures: 18/18 requests, final quota and Redis fixed-window
checks, cleanup success, near-zero event-loop SQL, lower lag and Redis
latency, improved concurrent throughput. Six samples per phase are too few
for a robust production percentile or SLA. Cloud speedup is not yet measured.
If no improvement, investigate SQL round trips and admission lock contention
before altering limits. The previous isolated 503 cause remains unconfirmed.

Local validation of this package
--------------------------------
296 pytest tests passed (19 existing Alembic deprecation warnings).
10 SQLite concurrency checks passed.
Offline cloud diagnostic: 12/12 requests, 0/240 SQL cursor executions on the
event loop, 0 outstanding measured checkouts, quota and simulated Redis checks
passed. Local TCP performance: 24/24 measured requests, cancellation and
recovery passed. No live cloud or external model calls were made.
