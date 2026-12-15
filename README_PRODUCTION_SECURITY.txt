AI Gateway - production configuration security (Upgrade 3)
==========================================================

Scope: configuration and startup safeguards. No database schema change or new
Python dependency. Development behavior remains available. This is not hosted
acceptance or a guarantee that any provider account is free of charges.

New and modified files:
  gateway/production_security.py       new policy module
  gateway/config.py                    production catalog and admin validation
  gateway/db.py                        production transport check, also for Alembic
  gateway/main.py                      preflight before engine; verified transport
  scripts/start.py                     explicit hosted launcher and preflight
  tests/test_production_security.py    synthetic, offline configuration tests
  tests/test_api_abuse.py               production test uses realistic config/doubles
  tests/test_startup_schema_policy.py   production test uses realistic config/doubles
  README_PRODUCTION_SECURITY.txt       this file

Development: use the existing python scripts/start.py command and existing local
.env. Direct ASGI imports still default to development for isolated tests. APP_ENV
must be development or production, not a misspelled value. No production .env is
loaded by the explicit hosted launcher.

Deployment (NOT ready to execute until deployment acceptance): set APP_ENV=production
in the hosting service and run python -m scripts.start --production. This validates
all settings and PORT before invoking the existing bounded migration routine.
Uvicorn binds 0.0.0.0 on PORT (default 8000), disables access logs and forwarded-header
interpretation. Do not expose that listener directly to the Internet without a
trusted TLS-terminating edge. Per-peer abuse throttles may see a shared reverse
proxy peer until trusted proxy policy is verified. Existing Dockerfile, Render
configuration and CI workflow have NOT been updated in this patch; deployment
must wire this production launcher and pass its configuration. Never deploy
using a development entrypoint. Production direct ASGI startup also checks
policy, and production database connect checks TLS even for direct migrations.

Production settings to inject via hosting secret management, not a committed file:
  APP_ENV=production
  ADMIN_TOKEN=<random ASCII token, 32-512 printable non-space characters>
  DATABASE_URL=<credentialed PostgreSQL URL with the TLS options below>
  REDIS_URL=<credentialed rediss URL, without query options>
  MODELS_JSON=<explicit registry, example below>
  GROQ_API_KEY=<free-only account key, if Groq is configured>
  GEMINI_API_KEY=<free-only project key, if Gemini is configured>
  GROQ_FREE_TIER_CONFIRMED=1
  GEMINI_FREE_TIER_CONFIRMED=1
  GROQ_RPM=5
  GROQ_DAILY_REQUEST_LIMIT=20
  GROQ_DAILY_TOKEN_LIMIT=20000
  GEMINI_RPM=3
  GEMINI_DAILY_REQUEST_LIMIT=10
  GEMINI_DAILY_TOKEN_LIMIT=10000
  ABUSE_DISTRIBUTED=1
  ENABLE_DEMO=0
  SIMULATE_GROQ_FAILURE=0
  AUTO_CREATE_SCHEMA=0
  SEMANTIC_CACHE=0
  SEMANTIC_CACHE_REUSE=0
  EMBEDDING_FREE_CONFIRMED=0
  DATABASE_PREFER_IPV4=1  (optional, existing dynamic IPv4 resolver)
  PGVECTOR_ENABLED=1    (optional, existing migrated schema)
  REPORT_SCHEDULER_ENABLED=1 (optional; verify host sleeping restrictions)
  RECONCILE_APP_TOKENS=1 (optional, existing app quota reconciliation)

Only confirm provider free-tier flags after verifying current account/project
billing and free quotas. These are operator attestations, not billing APIs.
Only the configured generation providers need the corresponding explicit limits.
The conservative upper ceilings are project policy, not vendor rate limits.
Lower positive limits are permitted; raising ceilings requires reviewed source
changes. The existing generation token accounting is an estimate followed by
reconciliation, not a strict vendor invoice limit. Provider account-level
spending protections and no-paid-fallback configuration remain essential.

Example MODELS_JSON (one line; no credentials):
[{"alias":"groq-fast","provider":"groq","model":"openai/gpt-oss-20b","context":8192,"tier":"cheap","tools":true,"json_output":true,"free_confirmed":true},{"alias":"gemini-balanced","provider":"gemini","model":"gemini-3.5-flash-lite","context":8192,"tier":"balanced","tools":true,"json_output":true,"free_confirmed":true}]

The two exact provider/model pairs were selected from the project's previously
verified configurations. Revalidate their availability/free status before
hosting. A one-provider registry is valid. Unknown, demo, local and paid model
entries, malformed types, duplicate aliases and nonzero configured prices fail
startup. Missing prices mean unknown pricing, not actual measured zero charges.
No in-process registry/adapter overrides in production.

Administrator token: format/length checking does not measure entropy; generate
it securely, store in the host's secret manager, never reuse an app/provider key.
No production fallback to a file-generated admin token.

PostgreSQL URL: postgres/postgresql/postgresql+psycopg, explicit credentials,
single hostname and database, no host/service/hostaddr or other query overrides.
Required query: sslmode=verify-full&sslrootcert=system&gssencmode=disable
Optional: channel_binding=require or prefer. Preserve URL-escaped credentials.
Use a libpq with system trust support (17+ policy) and a usable system CA store.
PGSERVICE, PGSERVICEFILE and PGHOSTADDR overrides are rejected in production.
Existing DATABASE_PREFER_IPV4 resolution preserves original TLS hostname.
Real certificate validation against Neon and driver/platform compatibility
must be checked separately before deployment; do not weaken TLS to work around
missing CA certificates. This is configuration validation, not a live handshake.

Redis: authenticated rediss:// URL, DB 0 only, no query overrides (redis-py URL
options can override connection kwargs). Production sets ssl_cert_reqs=required
and ssl_check_hostname=True; startup requires a successful Redis PING.
Redis outages after startup continue to fail closed for protected routes.
Readiness remains database-only after successful startup. Distributed rate
limiting command costs and reverse proxy behavior remain deployment checks.

Optional embedding reuse: enable only after account/data-policy verification.
  SEMANTIC_CACHE=1
  SEMANTIC_CACHE_REUSE=1
  EMBEDDING_FREE_CONFIRMED=1
  GEMINI_FREE_TIER_CONFIRMED=1
  GEMINI_API_KEY=<free-only key>
  EMBEDDING_MODEL=gemini-embedding-001
  EMBEDDING_RPM=2
  EMBEDDING_DAILY_REQUEST_LIMIT=20
  EMBEDDING_DAILY_TOKEN_LIMIT=5000
  EMBEDDING_MAX_INPUT_CHARS=4000
These are maximum allowed values, not provider quotas. The embedding input
budget counts UTF-8 bytes, not actual embedding tokens. Public opt-in and all
existing cache privacy controls still apply. Keep semantic reuse disabled for
Finance and PulseWatch private data. No change to cache behavior in this patch.

Production outbound HTTP: existing HTTPS provider bases; configured adapters only;
TLS verified, redirects disabled and HTTPX trust_env=False. Local development
keeps its existing environment proxy behavior. Production resource-init errors
are sanitized by type. Do not pass arbitrary config exception text from secrets
into logs. This does not establish that a hosted reverse proxy or third-party
provider is safe for private data.

Tests: run python -m pytest tests/test_production_security.py tests/test_api_abuse.py
 tests/test_startup_schema_policy.py tests/test_lifecycle.py tests/test_database_ipv4.py
 tests/test_startup_reliability.py (on one line). Use isolated development env,
no cloud credentials, scheduler disabled, temporary DATA_DIR. Production tests
use a real config validator with synthetic non-resolving URLs, local SQLite
injected only at the connection boundary, and Redis/HTTP connection doubles or
client construction without network I/O. The production schema/abuse assertions
are preserved in the two updated tests, with the now-invalid old fixture setup
replaced. No external LLM calls are needed. Full regression and live TLS/Redis
acceptance remain required before hosting.
