AI Gateway v1 — bounded cloud integration performance probe
==========================================================

Installation: merge scripts/cloud_performance_probe.py and
 tests/test_cloud_performance_probe.py into your project. Keep the existing
 scripts/performance_probe.py. No Gateway source replacement, migration, or
 dependency upgrade is needed. The live mode uses the psycopg and redis
 packages already required by the previously tested Neon/Upstash configuration.

1. Stop the normal Gateway server and activate the existing virtual environment.
2. Verify syntax and run the new offline unit tests:
   python -m py_compile scripts\cloud_performance_probe.py tests\test_cloud_performance_probe.py
   python -m pytest -q tests\test_cloud_performance_probe.py
   python -m pytest -q
3. Optional offline end-to-end smoke test (SQLite plus in-memory Redis double):
   python -m scripts.cloud_performance_probe --offline --samples 4
4. Before live mode, check the Neon and Upstash dashboards. Confirm available
   free-tier compute/storage/command allowances, no paid plan or overage, and
   use the existing intended test database/Redis project. Do not enable billing.
   The runner cannot inspect provider billing settings or guarantee zero cost.
5. In Windows CMD, paste the DIRECT (not pooled) Neon connection string locally:
   set /p "CONCURRENCY_DATABASE_URL=Paste direct Neon connection string: "
   Verify that it points to your intended Neon project. It must have sslmode=require,
   verify-ca, or verify-full. Never paste a secret into a chat or upload .env.
   Redis is read from the REDIS_URL entry in .env, or an explicitly set
   CLOUD_PERFORMANCE_REDIS_URL. It must be a rediss:// Upstash URL. Other .env
   entries are not loaded. No fallback to the live DATABASE_URL is allowed.
6. Run ONCE:
   python -m scripts.cloud_performance_probe --cloud --confirm-free --samples 6
7. Clear the temporary direct URL even if the run fails:
   set CONCURRENCY_DATABASE_URL=
   set CLOUD_PERFORMANCE_REDIS_URL=
8. Upload only cloud_performance_report.json (or sanitized console failure output
   if no report was created). Do not auto-retry a failure.

Cloud run design and limits
---------------------------
- One loopback HTTP server using the actual Gateway routes, explicit demo-only
  registry and a 50 ms simulated provider delay. No LLM or embedding requests.
- 3 phases at 1, 2, and 4 concurrent clients, same samples per phase (4..8,
  default 6). Default 18 measured inference requests plus two warmups and
  three quota/rate-limit test requests, i.e. 23 HTTP inference submissions.
  Maximum 24 measured and 29 total. Max 32 logical Redis EVAL invocations;
  startup PING and cleanup DELETE/EXISTS are separate. Library/network retries
  and actual provider usage accounting are not measured by this limit.
- PostgreSQL creates a unique gw_perf_<random hex> schema using the explicit
  direct DSN. All test connections have search_path set to ONLY that schema
  and verify it before use. Lock/statement timeouts are bounded. The existing
  Base.metadata is used to create only the disposable tables, not Alembic or
  pgvector migrations. No application tables in public are used or modified.
  The 3+2 PostgreSQL pool matches the existing gateway configuration.
- Redis uses the existing gateway Lua rate-limit script, with a unique
  gwperf:<random hex>: prefix and only freshly created application IDs. The
  original 120-second key TTL is retained. Cleanup deletes and checks only the
  exact keys touched; no scan, FLUSHDB, or existing key reset.
- The benchmark never starts the reports scheduler, semantic cache or embedding
  pipeline. Temporary admin/application credentials are not reported. Logging
  and exception text are suppressed in the probe to avoid exposing credentials.
- Checks: every measured request must return a successful demo response; no
  outstanding database checkouts at phase boundaries; daily token cap rejects;
  Redis fixed-window test returns 200 then 429 for an RPM=1 app. If the latter
  crosses a UTC minute, it is marked inconclusive, not silently retried.
- On normal exit, stops its server, deletes/checks its Redis keys, and drops and
  verifies its exact temporary schema. A failed cleanup marks the run failed.
  A crash, forced process termination or outage may leave a schema (the report
  or console gives its exact generated name). Do not use a wildcard DROP.
  Check that exact schema in Neon and consult before removing it manually.
  Redis keys normally expire in 120 seconds if exact cleanup fails. No ongoing
  benchmark service or scheduled job is created.

Measurement semantics
---------------------
- latency_ms: measured client-to-local-Gateway HTTP time for successful requests.
- pool_acquisition_ms: Pool.connect elapsed time including queue wait, pre-ping,
  and any physical connection establishment (not pure connection-pool waiting).
- transaction_until_end_requested_ms: elapsed from SQLAlchemy begin event until
  commit/rollback requested, EXCLUDES actual final driver commit/rollback I/O.
- driver_commit_ms and driver_rollback_ms: dialect driver operation durations;
  rollback samples include connection resets and may be no-ops.
- sql_cursor_execution_ms: successful cursor execute durations, not full fetch,
  ORM materialization, transaction commit or all network time.
- redis_eval_ms: elapsed Redis Lua request through the client, including network
  and client overhead; in offline mode it measures only a Python test double.
- Measurements overlap and must not be summed into an end-to-end latency budget.
  Samples are pooled across requests in each phase, not per-request traces.
  Percentiles are nearest-rank; at 4..8 request samples P95/P99 are essentially
  maxima. SQL component sample counts are larger but not independent requests.
- CPU time and peak process memory cover server and load generator combined.
- Measured integration is from your laptop, not from deployed cloud compute.
  No sustained capacity, production SLA, actual external-provider latency or
  true production connection saturation can be inferred from this small run.
- The offline smoke test does not validate PostgreSQL DDL or actual Redis Lua,
  network or TLS behavior. The live run is required to establish those results.
