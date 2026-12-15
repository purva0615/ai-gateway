Runtime prompt versioning (v1)
==============================
Merge the folders into the existing project; do not delete existing files or folders.
Back up gateway/main.py, gateway/db.py, static/app.js, tests/test_pgvector_migration.py.
Stop the server before copying. The start script automatically runs Alembic upgrade head,
so do not restart until the database migration has been reviewed and applied.

New API: POST /v1/chat/completions accepts an optional prompt object:
{"name":"finance-advisor","version":"latest","variables":{"currency":"INR"}}
Use a positive integer version to pin or roll back, or omit version for latest.
Create versions with existing admin prompt registry. Template example:
You are a budgeting assistant. Use {{currency}}. Be concise.
Only simple double-brace identifiers are accepted; literal double-brace pairs and
ambiguous triple braces are rejected. Existing templates are not rewritten; review
old templates before runtime use. Variables are strings, required exactly once per
name in the mapping (a placeholder may repeat), maximum 32 variables, 2000 characters
per value, 12000 template characters and 30000 rendered characters. Literal substitution
is not a defense against LLM prompt injection; use controlled values, not raw secrets.
Managed requests cannot also supply system/developer messages. Rendered instructions
are inserted before context and quota calculation. The prompt object is not sent upstream.
Managed requests bypass exact and semantic caches regardless of public cache headers.
Existing unmanaged requests retain existing behavior.
Non-stream responses expose gateway.prompt (name, version, template_sha256).
Stream responses expose X-Prompt-Version and X-Prompt-Template-SHA256 headers.
The request log stores those three metadata fields only, not rendered variables.
GET /v1/prompts/{name}/latest is application-authenticated and scoped.
Dashboard: API playground has optional prompt name, version and variables fields.

Testing (Windows CMD, isolated test terminal):
set DATABASE_URL=
set REDIS_URL=
set MODELS_JSON=
set APP_ENV=development
set SEMANTIC_CACHE=0
set SEMANTIC_CACHE_REUSE=0
set EMBEDDING_FREE_CONFIRMED=0
set SIMULATE_GROQ_FAILURE=0
python -m pytest -q

Database preview (no schema changes):
set DATABASE_URL=
python -m scripts.migrate_runtime_prompts
Expected pre-migration revision 0002_pgvector_cache, three columns missing.
Confirm the Neon target and a free recovery option before applying.
After approval: python -m scripts.migrate_runtime_prompts --apply
Then preview again; expected 0003_runtime_prompts and three nullable columns.
Existing records are not backfilled; historical prompt identities are unknown.
PostgreSQL downgrade is deliberately blocked to avoid dropping telemetry.
PostgreSQL migration and browser integration have not been tested here.

No new dependencies, real LLM calls or embedding calls were used in offline testing.
Full uploaded/reconstructed suite: 110 passed (87 baseline + 23 new cases).
The cleanup script dependency was taken unchanged from the prior cache security upgrade
for local testing only; it is not included in this upgrade.
The previous pgvector migration test now targets revision 0002 explicitly instead of head.
After migration, use a dedicated demo-only application to test the feature without live calls.
Keep existing provider quotas and embedding settings unchanged.
