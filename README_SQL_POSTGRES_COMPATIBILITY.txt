AI Gateway — PostgreSQL UPSERT compatibility patch

Apply after AI_Gateway_SQL_Optimisation_Upgrade.zip. Replace the three matching
files in gateway/, scripts/, tests/. Keep the existing .env and migrations.

The previous live test failed its first two-instance admission assertion.
The two HTTP statuses were not printed; root cause remains unconfirmed.
The previous quota UPSERT treated INSERT rowcount == 1 as success. A driver
may not report that value reliably for INSERT. This patch uses a conditional
UPSERT with explicit RETURNING id, accepting only a returned row. A rejected
conflict returns no row. Initial amount > cap still rejects before SQL.
Existing quota transaction boundaries, locks and provider limits are unchanged.
SQLite must support RETURNING (3.35+); current Python 3.13 SQLite supports it.
No new dependencies, migrations, or live LLM calls.

The updated verifier observes legacy INSERT rowcount and stored value, checks
RETURNING on exact-cap and rejected updates, and rolls back the probe within
the existing temporary PostgreSQL schema. It prints only status codes,
allowlisted error categories/scopes and locally generated hexadecimal request
IDs when concurrent admission outcomes differ. No raw response body or SQL.
The actual PostgreSQL race is still required. This is not a confirmed fix for
the previous failure; Redis and other database failures remain possible.

Offline validation: 303 pytest tests passed in the build environment (19
existing warnings); SQLite concurrency 10/10; seven SQL tests include the
13-statement diagnostic budget and sanitized failure output checks.
No live PostgreSQL or Redis verification was performed in the build environment.

Windows CMD (normal server stopped, existing venv active):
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
  python -m py_compile gateway\main.py scripts\verify_concurrency.py tests\test_sql_optimisation.py
  python -m pytest -q tests/test_sql_optimisation.py
  python -m pytest -q
  python -m scripts.verify_concurrency --sqlite

Only after all offline tests pass and free allowances are confirmed:
  set /p "CONCURRENCY_DATABASE_URL=Paste direct Neon connection string: "
  python -m scripts.verify_concurrency --postgres --redis
  set CONCURRENCY_DATABASE_URL=
  set CLOUD_PERFORMANCE_REDIS_URL=

Share the full sanitized verifier output, including Legacy UPSERT probe and
PostgreSQL UPSERT RETURNING probe lines. Do not retry automatically or run
cloud performance benchmarks until the verification has been reviewed.
