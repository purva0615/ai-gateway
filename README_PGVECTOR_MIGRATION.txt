PGVECTOR MIGRATION — 0002_pgvector_cache

Add the three Python files at their matching relative paths. Keep existing
0001_initial.py, env.py, alembic.ini and gateway/db.py unchanged.
Stop all Gateway instances before any apply. Back up the database using a
verified method before schema changes. The preview does not modify schema.

From the project root in your activated Windows CMD:
  python -m pytest -q tests/test_pgvector_migration.py
  set DATABASE_URL=
  python -m scripts.migrate_pgvector

Check database/schema, revision, vector type, row count and foreign keys.
Only after reviewing the target and backup, run:
  python -m scripts.migrate_pgvector --apply
  python -m scripts.migrate_pgvector

Expected revision: 0002_pgvector_cache; embedding type: vector(768);
foreign key: cache_vectors(id) -> cache_entries(id) ON DELETE CASCADE,
validated; orphan vectors: 0. SQLite migration is a no-op for vector schema.

Existing valid vector rows are preserved. Invalid dimensions, null vectors,
orphan vectors or incompatible schema cause migration failure; no automatic
row deletions are performed. PostgreSQL transactional DDL is used by the
existing Alembic environment. Automatic PostgreSQL downgrade is intentionally
blocked to avoid dropping a preexisting table or extension. Use a reviewed
forward migration or verified backup for recovery. Do not stamp the revision.
Do not start the gateway before preview/review: scripts/start.py automatically
runs alembic upgrade head. Do not run the old enable_pgvector helper anymore.

Tests: SQLite migration lifecycle and PostgreSQL downgrade guard passed locally.
PostgreSQL upgrade, vector extension permission, cascade and existing-table
adoption have not been executed against a real PostgreSQL server here.
The original 0001_initial.py still uses mutable Base.metadata; freezing that
historical schema is separate future work. No new packages or LLM calls needed.
