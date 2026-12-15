"""Run after alembic upgrade head with a PostgreSQL account allowed to create extensions."""
from sqlalchemy import text
from gateway.db import connect
eng,_=connect()
if eng.dialect.name!='postgresql':raise SystemExit('Requires PostgreSQL')
with eng.begin() as c:
    c.execute(text('CREATE EXTENSION IF NOT EXISTS vector'))
    c.execute(text('CREATE TABLE IF NOT EXISTS cache_vectors (id VARCHAR(64) PRIMARY KEY REFERENCES cache_entries(id) ON DELETE CASCADE, embedding vector NOT NULL)'))
print('pgvector cache table created. Set PGVECTOR_ENABLED=1 and restart.')
