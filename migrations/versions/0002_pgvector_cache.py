"""Manage the optional PostgreSQL vector cache without deleting existing data."""
from alembic import op
import sqlalchemy as sa

revision = '0002_pgvector_cache'
down_revision = '0001_initial'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    if conn.dialect.name == 'sqlite':
        return  # SQLite uses the existing JSON embedding fallback.
    if conn.dialect.name != 'postgresql':
        raise RuntimeError('Unsupported database dialect for vector cache')
    conn.execute(sa.text('CREATE EXTENSION IF NOT EXISTS vector'))
    schema = conn.scalar(sa.text('SELECT current_schema()'))
    if not schema:
        raise RuntimeError('No current PostgreSQL schema')
    q = conn.dialect.identifier_preparer.quote
    parent = f'{q(schema)}.cache_entries'
    child = f'{q(schema)}.cache_vectors'
    inspector = sa.inspect(conn)
    if not inspector.has_table('cache_entries', schema=schema):
        raise RuntimeError('cache_entries missing in current schema')
    if not inspector.has_table('cache_vectors', schema=schema):
        conn.execute(sa.text(f'CREATE TABLE {child} (id VARCHAR(64) PRIMARY KEY REFERENCES {parent}(id) ON DELETE CASCADE, embedding vector(768) NOT NULL)'))
        return

    # Existing manually provisioned tables are adopted, never dropped.
    conn.execute(sa.text(f'LOCK TABLE {child} IN ACCESS EXCLUSIVE MODE'))
    columns = {c['name']: c for c in inspector.get_columns('cache_vectors', schema=schema)}
    if set(columns) != {'id', 'embedding'} or not isinstance(columns['id']['type'], sa.String):
        raise RuntimeError('Unexpected cache_vectors schema; inspect manually')
    if inspector.get_pk_constraint('cache_vectors', schema=schema)['constrained_columns'] != ['id']:
        raise RuntimeError('cache_vectors.id must be the sole primary key')
    typmod = conn.execute(sa.text('''SELECT a.atttypmod FROM pg_attribute a
        WHERE a.attrelid = to_regclass(:table) AND a.attname = 'embedding'
        AND NOT a.attisdropped AND a.atttypid = to_regtype('vector')'''), {'table': child}).scalar_one_or_none()
    if typmod not in (-1, 768):
        raise RuntimeError('Expected vector or vector(768) embedding column')
    invalid = conn.scalar(sa.text(f'SELECT count(*) FROM {child} WHERE embedding IS NULL OR vector_dims(embedding) <> 768'))
    if invalid:
        raise RuntimeError('Invalid vector dimensions or null embeddings; no records deleted')
    orphan = conn.scalar(sa.text(f'SELECT count(*) FROM {child} v WHERE NOT EXISTS (SELECT 1 FROM {parent} c WHERE c.id=v.id)'))
    if orphan:
        raise RuntimeError('Orphan vectors exist; review cleanup preview before retrying')
    if typmod == -1:
        conn.execute(sa.text(f'ALTER TABLE {child} ALTER COLUMN embedding TYPE vector(768)'))
    if columns['embedding']['nullable']:
        conn.execute(sa.text(f'ALTER TABLE {child} ALTER COLUMN embedding SET NOT NULL'))
    fks = [fk for fk in inspector.get_foreign_keys('cache_vectors', schema=schema) if 'id' in fk['constrained_columns']]
    if fks:
        if len(fks) != 1 or not (fks[0]['constrained_columns'] == ['id'] and fks[0]['referred_table'] == 'cache_entries' and (fks[0]['referred_schema'] or schema) == schema and fks[0]['referred_columns'] == ['id'] and fks[0].get('options', {}).get('ondelete', '').upper() == 'CASCADE'):
            raise RuntimeError('Unexpected existing foreign key; inspect manually')
        # Validate even a preexisting NOT VALID constraint.
        conn.execute(sa.text(f'ALTER TABLE {child} VALIDATE CONSTRAINT {q(fks[0]["name"])}'))
    else:
        conn.execute(sa.text(f'ALTER TABLE {child} ADD CONSTRAINT fk_cache_vectors_cache_entry FOREIGN KEY (id) REFERENCES {parent}(id) ON DELETE CASCADE'))


def downgrade():
    if op.get_bind().dialect.name == 'sqlite':
        return
    raise RuntimeError('Non-destructive policy: PostgreSQL vector migration cannot be downgraded automatically; restore a verified backup or use a forward migration.')
