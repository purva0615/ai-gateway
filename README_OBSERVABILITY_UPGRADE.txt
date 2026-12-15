AI GATEWAY v1 - OBSERVABILITY AND TELEMETRY UPGRADE
================================================
Install from the project root, with the normal Gateway stopped. Merge the
folders; replace only these existing files:
  gateway/main.py
  gateway/db.py
  gateway/quota.py
  scripts/start.py
  tests/test_prompt_runtime.py
Add:
  gateway/telemetry.py
  migrations/versions/0004_observability.py
  scripts/migrate_observability.py
  tests/test_observability.py
  README_OBSERVABILITY_UPGRADE.txt
No dependency installation or .env changes are required. Back up replaced
source files outside the project first. Do not start the Gateway until the
migration has been previewed and applied to the intended database.

OFFLINE VERIFICATION (Windows CMD)
---------------------------------
Activate the existing venv. From the project root, clear live overrides:
  set DATABASE_URL=
  set REDIS_URL=
  set MODELS_JSON=
  set CONCURRENCY_DATABASE_URL=
  set APP_ENV=development
  set SEMANTIC_CACHE=0
  set SEMANTIC_CACHE_REUSE=0
  set EMBEDDING_FREE_CONFIRMED=0
  set SIMULATE_GROQ_FAILURE=0
  python -m py_compile gateway\main.py gateway\db.py gateway\quota.py gateway\telemetry.py scripts\start.py scripts\migrate_observability.py migrations\versions\0004_observability.py tests\test_prompt_runtime.py tests\test_observability.py
  python -m pytest -q tests\test_observability.py
  python -m pytest -q
  python -m scripts.verify_concurrency --sqlite
Expected: 21 new tests pass, and 7 SQLite concurrency checks pass.
The supplied source includes 148 collected prior tests; 169 combined pass in
the reconstructed environment (static/index.html supplied from prior project
snapshot). Your prior full project had 160 tests, so 181 is the expected
combined count if all other files remain present. The older runtime prompt
migration tests now explicitly target 0003; new tests cover upgrade to head.

NEON MIGRATION (do not apply until preview and target are checked)
---------------------------------------------------------------
  set DATABASE_URL=
  python -m scripts.migrate_observability
Expect PostgreSQL, your intended database and schema, revision
0003_runtime_prompts, and the 13 new nullable columns missing (on a normal
existing database). Verify backup/recovery availability before applying.
After confirming the intended target:
  python -m scripts.migrate_observability --apply
  python -m scripts.migrate_observability
Expect revision 0004_observability and all 13 columns present and nullable.
Migration is additive; no historical rows are backfilled or deleted. Legacy
measurements stay NULL (unknown). PostgreSQL downgrade is intentionally
blocked to avoid losing telemetry. The script uses DATABASE_URL if nonempty,
otherwise reads DATABASE_URL from the existing .env; no SQLite fallback.
No credentials are printed by its own diagnostics. No provider calls.

RUNTIME (only after successful migration)
----------------------------------------
In a fresh CMD window, activate the existing venv and run the existing
  python scripts/start.py
The updated launcher disables the default raw Uvicorn access log; privacy-
minimised structured JSON request events are emitted through Uvicorn's error
logger hierarchy at INFO. They include a generated request ID, fixed route
category, authenticated application ID (if available), HTTP status, duration,
transport completion/disconnect observation, inference outcome and quota scope.
No raw URL/query, API key, header, prompt, response content, tool name/argument
or exception message is added to these events. Unexpected third-party/server
exception logging is not guaranteed to be redacted. Never put secrets in URLs.

A server-generated X-Request-ID is added to responses that reach the middleware
(normal completions, handled errors and streaming); the same ID is persisted
in the requests table and returned in the existing non-stream gateway metadata.
Caller-supplied IDs are ignored. This is correlation within the Gateway, not
OpenTelemetry distributed spans or trace propagation across client services.

Use an existing dedicated DEMO test app and key for zero external inference.
Make an explicit demo-primary request only if demo is allowed by its policy.
Do not use auto for this smoke test. With GATEWAY_KEY set in the same CMD:
  curl.exe -sS -H "Authorization: Bearer %GATEWAY_KEY%" "http://127.0.0.1:8000/v1/telemetry?limit=5"
For one persisted request, use its X-Request-ID or gateway.request_id:
  curl.exe -sS -H "Authorization: Bearer %GATEWAY_KEY%" "http://127.0.0.1:8000/v1/telemetry/REQUEST_ID"
The list includes an application-only UTC day/month quota snapshot, 1-100 recent
request records (default 20), and their attempts. Both endpoints require a
client app key. Other applications' request IDs return 404; admin token is not
an app key. Existing admin request listing includes new fields. GET telemetry
makes no LLM or embedding calls. The usual key auth updates last_used.

METRIC SEMANTICS AND LIMITATIONS
-------------------------------
* requests.latency is the existing post-initial-admission processing latency.
  HTTP event duration includes auth, validation, admission and response send.
* first_output_ms is elapsed time after initial admission until the first
  nonempty generated streaming payload (text/reasoning/tool bytes), not a
  provider-token timestamp or client-observed network TTFT. Role-only chunks
  do not count. Non-streaming or no generated output: NULL.
* estimated_input_tokens is the existing estimator including tool/schema
  context; max_output_tokens is the requested cap, not consumed tokens.
* tools_requested and structured_output_requested are boolean intent flags,
  not actual tool executions or schema adherence.
* cache_state is bypass, miss, exact_hit, semantic_hit, lookup_error,
  semantic_bypass or semantic_error. This records the last observed cache
  decision, not every cache sub-operation. Embedding budgets remain independent.
* outcome distinguishes success, quota_rejected, provider_rejected,
  provider_unavailable, stream_failed, cancelled, database_unavailable and
  internal_error on completed persisted paths. HTTP 200 can carry an SSE
  error; use outcome/status, not HTTP status alone. In-flight rows have NULL
  outcome. Process crashes and failures before finalisation can leave pending
  records. Failure recording is best-effort when the database is unavailable.
* reserved_tokens is the original committed per-attempt reservation.
  app_accounted_tokens and provider_accounted_tokens describe the quota
  accounting after settlement, or the retained reservation while unsettled.
  All three are stored at reservation time; settlement updates are atomic
  with the existing counters. Daily/monthly app release behavior is unchanged.
  Provider counters remain conservative. No double counting or additional
  reservation is performed for telemetry. trusted_total_tokens is the validated
  provider total accepted by existing settlement rules, not an independently
  audited bill. An estimated=false attempt can still have an invalid total;
  demo usage is estimated. Unknown/failed attempts retain quota; 0 reported
  input/output on failed attempts does not prove zero provider work.
* Cache hits have no generation attempt, not a fabricated zero-token attempt.
  Existing cost fields are based on configured rates, not invoices.
* Quota snapshots include conservative reservations and can exceed limits after
  valid reported overage or limit changes. They are current counter readings,
  not the sum of only the returned recent records; remaining is floored at 0.
  No global/provider balances are returned to clients. RPM limit is configured
  value only; no additional Redis read for live minute usage.
* Requests rejected before initial admission (e.g. invalid keys, invalid
  model, request RPM), and requests when DB is unavailable, are observed in
  structured logs rather than creating extra database writes on every rejection.
  Those events are NOT in client historical reports. Unhandled 500 responses
  generated outside user middleware may not have X-Request-ID. ASGI transport
  completion/disconnect fields are observations, not delivery acknowledgements.
* Logs are local stdout/stderr via Uvicorn; no hosted collector, durable event
  history, third-party monitoring, real distributed tracing, or new alert/report
  scheduler is implemented here. Future reports must disclose coverage.

VALIDATION
----------
169 offline pytest tests passed (148 existing + 21 new), 13 warnings in 11.03s.
Separate offline SQLite concurrency verification: 7/7 passed.
PostgreSQL migration and multi-instance Redis re-verification on your laptop
remain pending. No live cloud databases, real provider calls or paid services
were used in preparing this upgrade. Keep all previous project files.
