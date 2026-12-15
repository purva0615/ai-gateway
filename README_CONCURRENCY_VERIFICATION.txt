AI Gateway v1 — concurrency integration verification

INSTALL: Add scripts/verify_concurrency.py to the existing project. No source
replacement, new dependency, .env edit, or schema migration is required.
Keep the normal Gateway server stopped. Run from the project root in the venv.

1. python -m scripts.verify_concurrency --sqlite
   Seven checks against a temporary SQLite file; no network or .env read.

2. python -m scripts.verify_concurrency --postgres
   EXPLICIT LIVE DATABASE ACTION: creates a randomly named gw_verify_<uuid>
   schema in the configured PostgreSQL database, creates test tables and rows,
   and drops only that exact schema in finally. No public application records,
   counters, keys, reports or migration revisions are edited. Reads the public
   vector extension and validated cascade constraint, and tests the actual
   0002 migration's table creation and cascade in the isolated schema.
   Requires an existing pgvector extension in public and schema creation rights.
   Uses two independent app instances, event loops and DB connection pools.
   If the Neon connection uses a -pooler hostname, use a direct connection
   string from your existing Neon project (disable connection pooling in the
   Connect dialog). In CMD set CONCURRENCY_DATABASE_URL=<direct URL>, privately.
   Do not modify .env or share the URL. Clear it with set CONCURRENCY_DATABASE_URL=
   when finished. Do not enable a paid feature. If schema creation is not allowed,
   stop and report the error; do not change permissions or run manual DDL.

3. python -m scripts.verify_concurrency --postgres --redis
   Same checks, using the configured Upstash Redis for request limiting instead
   of the database fallback. Adds only randomly scoped application RPM keys
   that expire after 120 seconds. No flush, production key deletion or reset.
   Run only within existing free-tier DB/Redis allowances.

All inference uses an injected fake Groq adapter and a synthetic model registry.
The reported 30-token response is simulated. Provider limits are test-only in
this subprocess and temporary schema; no production quotas are changed.
Tests use fixed UTC windows; a rate test crossing a minute retries with a fresh
app, up to three attempts. A daily/monthly boundary may require a rerun.
If a test fails, the script returns exit code 1 and attempts cleanup. A hard
process kill or lost DB connectivity may leave a temporary schema. Do not drop
anything manually without checking the exact printed schema identifier.
The final ALL CHECKS PASSED message is printed only after cleanup completes.

LIMITATIONS: SQLite smoke test executed successfully (7/7). Real PostgreSQL,
pgvector and Redis branches are not executed in the authoring environment.
This is bounded integration testing, not a load benchmark, fairness proof,
real provider usage verification, or test of multi-process deployment. Provider
network timeout/cancellation and database/Redis outage injection remain pending.
No external LLM or embedding calls. Cloud DB/Redis operations still consume
existing free-tier infrastructure allowances.
