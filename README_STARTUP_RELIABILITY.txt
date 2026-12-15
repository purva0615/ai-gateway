AI Gateway v1 - Startup reliability patch

Replace only scripts/start.py, gateway/db.py, gateway/main.py,
migrations/env.py and add tests/test_startup_reliability.py.
No new dependencies, migration revisions, credentials or .env changes.
Back up files outside the repository first. Stop the running gateway before replacing.

Behavior:
- Nonempty shell variables continue to override .env.
- PostgreSQL psycopg connection timeout is 10 seconds (per connection attempt;
  DNS and multi-host behavior may differ). SQLite settings are unchanged.
- Launcher migration subprocess timeout is 45 seconds per attempt.
- Up to three attempts, with 1 and 2 seconds backoff, ONLY for operational
  connection failures classified before migration execution. SQLSTATE 08,
  57P03 and missing SQLSTATE are eligible; known other codes are not.
  Missing SQLSTATE is ambiguous and can include permanent errors.
- No automatic retry on timeout or failure after connection. A timed-out
  migration may have committed before the process was terminated; inspect state.
- Launcher discards child stdout/stderr to avoid leaking sensitive details;
  direct Alembic invocations retain their usual diagnostic output. Do not share
  raw errors containing credentials. Exit code 75 is an internal retry marker.
- Uvicorn lifespan logs schema stage, Redis and total resource initialization.
  Redis connect timeout 3s, socket timeout 2s, startup ping wait 5s.
- No total end-to-end hard deadline for Uvicorn/lifespan; no guarantee of faster
  successful startup. Runtime framework tracebacks are not globally redacted.
  The migration subprocess budget is up to 138s plus process overhead in the
  worst retry sequence; timeout on any attempt stops further retries.

Validation (from project root, active venv):
  python -m pytest -q tests/test_startup_reliability.py tests/test_lifecycle.py
  python scripts/start.py
In another CMD:
  curl --connect-timeout 5 --max-time 10 http://127.0.0.1:8000/ready

Focused suite: 23 passed in Linux test workspace using the supplied files plus
previous local project files. Fresh isolated SQLite migration reached 0006 head.
Full regression displayed 100% progress but process did not exit before timeout;
no final pass count certified. Windows and real Neon outage behavior unverified.
Do not deliberately break the live database connection or use paid services.
