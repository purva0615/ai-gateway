AI Gateway: deterministic client recommendations

Install with the Gateway stopped. Back up gateway/main.py, gateway/analytics.py,
and gateway/telemetry.py. Merge the supplied gateway and tests directories,
replacing only supplied files. No new dependencies, configuration or migrations.

GET /v1/recommendations?days=7 (default 7, range 1..31) or use start and end
UTC dates (end exclusive). Authenticated application key required. Uses the
same bounded tenant-scoped analytics as /v1/analytics/usage, without comparison.
No inference, no quota changes, no automatic settings changes. Authentication
still updates key last_used as usual. The legacy POST /v1/optimisation endpoint
is unchanged and DOES invoke inference; use the new GET endpoint for reports.

Rules version 1.0: current quota pressure >=80%; output share >=70% or mean
input >=1000 with >=20 successful real-provider reported attempts; P95 >=2000ms
with >=20 successful request latency samples; cache observations, repeated
attempts, accounting gaps, released reservations, estimated usage, multi-model
experiments and missing price coverage. These are advisory heuristics, not
statistical proof or client-configured notifications. No monetary savings
predictions. No model rankings from unmatched traffic. No private caching advice.
Historical ranges include current quota snapshots, explicitly labelled as current.

Analytics correction: request-level statuses now count requests, not attempts.
New attempt_statuses preserves separate attempt status counts in combined
summaries. Model/provider-only breakdowns retain their attempt statuses.
Successful_requests, successful_cached_requests and successful_non_cached_requests
are explicit. This corrects the previous statuses collision; consumers relying
on its accidental attempt-count meaning must use attempt_statuses instead.

Run python -m py_compile gateway/main.py gateway/analytics.py gateway/telemetry.py gateway/recommendations.py tests/test_recommendations.py
Then python -m pytest -q tests/test_recommendations.py
Then python -m pytest -q
Then python -m scripts.verify_concurrency --sqlite
Use isolated test environment as before; no live credentials needed.

Reconstructed upload: 219 tests passed, including 19 new tests and 12 evaluation
scoring tests. Static frontend placeholder used for test app mounting. SQLite
concurrency: 7 checks passed. Live PostgreSQL endpoint verification pending.
Analytics still has bounded per-query workloads but no dedicated rate limiter;
pre-admission events remain log-only, and no frozen snapshot is guaranteed.
