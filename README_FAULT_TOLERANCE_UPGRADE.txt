AI Gateway v1 - Fault tolerance upgrade
======================================
Files: replace gateway/main.py and gateway/providers.py; add
 tests/test_fault_tolerance.py and this README. Merge directories, never
 delete an existing directory. No schema, configuration or dependency changes.

1. Keep the server stopped; back up the two existing Python files.
2. Copy the files into your project.
3. In the isolated testing CMD, clear DATABASE_URL, REDIS_URL, MODELS_JSON,
   CONCURRENCY_DATABASE_URL and set APP_ENV=development, SEMANTIC_CACHE=0,
   SEMANTIC_CACHE_REUSE=0, EMBEDDING_FREE_CONFIRMED=0, SIMULATE_GROQ_FAILURE=0.
   Do not change the .env file or run the server in this testing shell.
4. python -m py_compile gateway/main.py gateway/providers.py tests/test_fault_tolerance.py
5. python -m pytest -q tests/test_fault_tolerance.py
   Expected: 32 passed.
6. python -m pytest -q
   Reconstructed suite: 148 passed (116 existing + 32 new).
   Expected laptop baseline: 160, if the previous 128 tests are still collected.
7. After tests pass, restart from the normal server CMD; verify /ready and
   authenticated /admin/routing-advice. Do not make real provider calls for
   fault injection. Do not modify your cloud service configuration.

Behaviour:
- Per-attempt non-streaming generation deadline: 60 seconds; streaming reads
  use a 120-second per-attempt deadline. Existing HTTPX operation timeouts
  remain. Cooperative cancellation only; these are not total request SLAs,
  and streaming downstream backpressure is not bounded by the upstream timeout.
- Retryable provider errors may fall back on auto requests, subject to eligibility,
  cooldown and quota checks. Explicit aliases never switch models. Nonretryable
  provider errors do not fall back. Gateway-local quota rejection remains final.
- Redis admission failure remains fail-closed. SQLAlchemy operation errors now
  return a generic HTTP 503 rather than exposing database details. If the SSE
  response is already started, an error event is used instead of changing HTTP
  status. No successful DONE is sent after failed accounting or missing terminal
  finish reason. Failure telemetry is best-effort and does not mask the original
  exception. The upstream iterator is explicitly closed.
- Uncertain usage on failures/cancellations is retained conservatively. A lost
  database connection after inference may leave a reserved attempt/pending log;
  no automatic refund or durable repair is introduced. Existing quota and cache
  policies remain unchanged.

Test scope: mocked HTTP provider, simulated Redis admission failure, injected
SQLite SQL failures, and in-process ASGI task cancellation. The reconstructed
project uses uploaded source/tests, prior migration and cleanup files, and a
static HTML file. No real providers, PostgreSQL or Redis were contacted. Existing
live concurrency tests remain separate. Actual TCP disconnect, real provider
accounting, cloud outages, connection timeouts and load testing remain pending.
Readiness continues checking the database, not continuous Redis health.
