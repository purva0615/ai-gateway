AI Gateway v1 — SQL round-trip optimisation

Merge gateway/main.py (replace), tests/test_sql_optimisation.py (add).
Examples are offline reference reports. No dependencies, migrations or .env changes.

Changes:
- Authenticate active keys and enabled applications in one joined SELECT; retain last_used update.
- Replace each counter insert-if-absent + guarded UPDATE with one guarded UPSERT.
  The insert path rejects an amount above its limit before executing SQL. The conflict
  path only increments when current value <= limit - amount. Rejection retains scope,
  HTTP status, Retry-After, and the enclosing transaction rollback. This relies on the
  existing invariant of nonnegative counters and positive reservation amounts.
- Final request telemetry uses one UPDATE rather than SELECT followed by UPDATE;
  missing rows raise an error. Existing failure handling remains in place.
- Keep all commit boundaries, quota ordering, worker limits, provider invocation ordering,
  notifications and cache ownership checks unchanged. No transaction consolidation in
  this increment: the existing durability and accounting boundaries are intentionally retained.

Offline demo + Redis double benchmark: 13 SQL cursor executions per request (was 20),
6 checkouts and 5 commits unchanged. All measured SQL off the event loop. This is a
35% reduction in statements, not a measured cloud latency or cost reduction. UPSERT
is classified as INSERT by the diagnostic tool even when it updates an existing row.
Other paths (managed prompts, tools, cache, fallback, real-token reconciliation and
notifications) have different counts. Live PostgreSQL testing is still required.

Tested: 301 pytest tests (19 existing warnings), 10 SQLite concurrency checks,
12 offline diagnostic requests, 24 local benchmark requests and cancellation/recovery.

Windows CMD (normal server stopped; activate existing .venv):
  python -m py_compile gateway\main.py tests\test_sql_optimisation.py
  python -m pytest -q tests/test_sql_optimisation.py
  python -m pytest -q
  python -m scripts.verify_concurrency --sqlite
  python -m scripts.cloud_performance_probe --offline --samples 4 --output cloud_sql_offline.json
  python -m scripts.performance_probe --samples 12 --concurrency 4 --output performance_sql_local.json

Only after offline verification and confirmation of free-tier allowances:
  set /p "CONCURRENCY_DATABASE_URL=Paste direct Neon connection string: "
  python -m scripts.verify_concurrency --postgres --redis
  python -m scripts.cloud_performance_probe --cloud --confirm-free --samples 6 --output cloud_sql_report.json
  set CONCURRENCY_DATABASE_URL=
  set CLOUD_PERFORMANCE_REDIS_URL=
Stop on any failure; preserve the sanitized report. Never share connection strings.
The integration runner and benchmark use isolated schemas; no external LLM calls.
Do not run a cloud benchmark until the PostgreSQL concurrency verification succeeds.
