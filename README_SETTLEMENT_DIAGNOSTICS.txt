AI Gateway — duplicate settlement diagnostics

Replace scripts/verify_concurrency.py only. No production code, dependency,
quota, or timeout changes. Retains previous PostgreSQL UPSERT probes.

1. Stop normal Gateway. Activate existing virtual environment.
2. python -m py_compile scripts/verify_concurrency.py
3. python -m scripts.verify_concurrency --sqlite --settlement-only
4. Confirm sufficient free-tier database allowance. Set direct Neon URL in
   CONCURRENCY_DATABASE_URL as before (no pooling).
5. python -m scripts.verify_concurrency --postgres --settlement-only
6. Clear CONCURRENCY_DATABASE_URL and CLOUD_PERFORMANCE_REDIS_URL.
7. Share complete output (never credentials). Do not rerun full cloud suite
   until the targeted outcome is reviewed.

Targeted mode uses an isolated temporary schema, seeds one synthetic app,
request, attempt, and three counters, races two independent transactions,
checks exactly one successful settlement and counters [30,30,100], verifies
attempt accounting, and drops the schema in finally. No Redis, HTTP clients,
or external LLM requests. Existing schema isolation and timeouts retained.
The full suite also prints settlement stages if subsequently run.

Stage start/done/error lines show elapsed milliseconds, exception class,
driver class and SQLSTATE when available. No raw driver messages, SQL
parameters or connection strings. An error during transaction cleanup may
be reported at the enclosing stage. A successful isolated check does not
prove the full-suite failure is resolved. The runner's thread completion
limit is not a hard process kill; stalled native I/O can delay cleanup.

Offline validation: 303 pytest tests passed, 19 warnings; settlement-only
SQLite and full SQLite concurrency suite passed. Live PostgreSQL pending.
