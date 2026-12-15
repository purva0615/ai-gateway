"""Persist resolved prompt identity, without storing rendered instructions or variables."""
from alembic import op
import sqlalchemy as sa

revision = '0003_runtime_prompts'
down_revision = '0002_pgvector_cache'
branch_labels = None
depends_on = None


def upgrade():
    # 0001 uses current Base.metadata.create_all, so a fresh install may
    # already contain these nullable columns. Adopt them rather than duplicate.
    existing = {c['name']: c for c in sa.inspect(op.get_bind()).get_columns('requests')}
    for name, typ in [('prompt_name', sa.String(100)), ('prompt_version', sa.Integer()),
                      ('prompt_template_sha256', sa.String(64))]:
        if name not in existing:
            op.add_column('requests', sa.Column(name, typ, nullable=True))
        else:
            col = existing[name]
            if not (col['nullable'] and isinstance(col['type'], type(typ)) and
                    getattr(col['type'], 'length', None) == getattr(typ, 'length', None)):
                raise RuntimeError('Unexpected existing runtime prompt column: ' + name)


def downgrade():
    if op.get_bind().dialect.name != 'sqlite':
        raise RuntimeError('Use a forward migration or verified backup; downgrade would lose prompt telemetry')
    with op.batch_alter_table('requests') as batch:
        for name in ('prompt_template_sha256', 'prompt_version', 'prompt_name'):
            batch.drop_column(name)
