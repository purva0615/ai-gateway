AI GATEWAY V1 - API ABUSE PREVENTION (UPGRADE 2)
================================================

Prerequisite: the accepted API Boundary Security Upgrade. Stop Gateway before
installing. Back up replaced files and check original SHA-256 digests (normalize
CRLF to LF) before extraction. Never overwrite locally modified source silently.

Files:
  gateway/main.py                        integration and async authentication
  gateway/abuse.py                       new limiter and ASGI admission gate
  gateway/telemetry.py                   allowlisted abuse_scope log field
  tests/test_api_abuse.py                37 isolated security tests
  scripts/cloud_performance_probe.py     isolate test-only abuse configuration
  scripts/performance_probe.py           isolate test-only abuse configuration
  scripts/verify_concurrency.py          isolate test-only abuse configuration
  README_API_ABUSE_PREVENTION.txt        this document

No database migrations, schema changes, new Python packages or provider changes.

ADMISSION
---------
Per ASGI application instance: 8 inference/legacy optimisation, 16 management,
8 public HTTP, 2 health/readiness. These independent classes sum to 34 active
admitted requests, not 34 threads or provider calls. Requests above a class's
limit receive HTTP 503, Retry-After: 2, before body intake, database work or
inference. No admission queue. Slots span the full ASGI call (including SSE and
cleanup); release in finally. Existing generation semaphore remains in place.
The legacy optimisation endpoint uses the inference slot AND management RPM.

RATE LIMITS
-----------
Fixed windows of one minute: client auth global 600, observed peer 180;
admin auth global 180, observed peer 120; authenticated app management 60/app,
admin management 120. Auth attempts count both valid and invalid requests.
Malformed credentials do not trigger a DB lookup. Once auth limits reject,
there is no key lookup. Management limits apply after authentication and share
application identity across key rotation. Chat keeps its existing app RPM and
provider/token limits, independently of the new counters. Rate rejection is
HTTP 429, Retry-After: 60. A fixed window can permit a burst at its boundary.
Local counter storage is bounded to 4096 identities in a minute; new buckets
fail closed at capacity instead of evicting existing buckets. No raw token or
raw peer is logged or sent to Redis by this limiter. Peer hashes remain local.

DISTRIBUTED MODE
----------------
Development default: local abuse counters only (existing inference Redis RPM
still operates if Redis is configured). ABUSE_DISTRIBUTED=1 opts in to shared
abuse counters in development. Production defaults to 1 and rejects 0; invalid
values are rejected. With shared mode enabled, global auth and authenticated
management counters are enforced via atomic Redis EVAL, expiring new buckets
at 120 seconds, saturating at the limit. No raw credentials or peer addresses
are stored in Redis keys. A common Redis DB is required for shared limits, and
the server clocks should be synchronized. Use a dedicated Redis namespace/DB
for this application deployment. Per-peer and simultaneous admission limits
remain per instance, not distributed. Redis errors, malformed results, timeout
or absence return HTTP 503 with Retry-After: 5 for protected APIs. No fallback
to local-only mode in production. /ready still checks the database only; a
production Redis-aware readiness/startup policy remains a subsequent upgrade.

Protected requests add one logical EVAL for auth in shared mode, plus one for
successful authentication on a management route. Chat retains its existing
RPM EVAL. Actual Upstash command accounting and latency must be verified
before deploying; shared mode has NOT been live-tested. Do not enable shared
mode against live cloud Redis during these local verification instructions.

Per-peer identity is taken from the ASGI server, never directly from caller
X-Forwarded-For headers. The deployment must correctly configure trusted
proxies; a proxy's shared peer identity can make legitimate clients share a
limit. Global authentication caps may also be exhausted by other clients.
These are application-layer load bounds, not network DDoS mitigation, account
lockout or fairness guarantees. Public probes have concurrency limits, not
RPM limits. Network connection/header/slow-client controls and edge protection
remain deployment concerns.

TELEMETRY
---------
Errors carry an allowlisted abuse_scope and a request ID; logs include the same
safe scope without changing quota_scope. Early rejection is log-only, not an
inference request or quota reservation. A management rejection may have already
performed a legitimate key lookup. No new persisted telemetry fields.

ISOLATED PERFORMANCE/CONCURRENCY RUNNERS
---------------------------------------
The cloud performance probe's isolated demo harness previously set APP_ENV to
production. This activated the new distributed limiter, which its narrowly
scoped quota-only Redis test double intentionally rejects. For these isolated
probes only, set APP_ENV=development and ABUSE_DISTRIBUTED=0 explicitly, retaining
the same temporary database, provider test doubles, schema checks, original
quota EVAL cap, exact key cleanup and no real inference. The prior cleanup
failure diagnostic (schema_cleanup_error_type) is retained. The local and
concurrency runners also explicitly disable shared abuse counters to prevent
inherited environment flags. Performance output labels shared abuse limiting
as not measured. Production Gateway is NOT switched to development by this
change. Real distributed limiter latency/command counts are unmeasured.

VERIFICATION
------------
Linux isolated development run: 37 new abuse tests, 13 DB worker/SQL tests,
183 core/boundary tests (before final test clock/report labeling refinements),
23 performance/diagnostic helper tests. The SQL regression checks 13 cursor
operations per measured inference request, zero event-loop SQL and existing
commit accounting. Local TCP demo probe and SQLite concurrency checks passed.
No external provider, Redis or cloud DB requests made by these runs. Shared
Redis behavior was tested with a double, not actual Redis/Lua execution.
The wider regression run did not complete in the execution window; it must
not be counted as a pass. Full Windows regression and live hosted acceptance
are still pending. Re-run all relevant tests after installation.

Original normalized SHA-256 values:
  gateway/main.py 47f977a7317a1e4277d67946d48e106160e88a2ddfc6ad4b93db3fb7d713e181
  gateway/telemetry.py 4b6ba1bf87e5e84fe27c5ed16b7d070015706bec476cc6385635e615316018aa
  scripts/cloud_performance_probe.py b7c10ea661d33843f2ccc10b8b26e7c9026d248747ce4dc55bdc44be8990bec5
  scripts/performance_probe.py 6383f00510e806b23e5e86d6c8a1b7420d6dab54beca3f51e47df53c263e5431
  scripts/verify_concurrency.py 8dc6e8a023193449a51d3c60ad7c1f960adfd70261a292d944e0266e534901e0

Do not commit/push/deploy until local acceptance and the remaining security
upgrades are complete. Maintain the strict free-tier-only budget.
