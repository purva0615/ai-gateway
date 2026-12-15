"""Add nullable operational metadata; historical unknown values stay NULL."""
from alembic import op
import sqlalchemy as sa

revision = '0004_observability'
down_revision = '0003_runtime_prompts'
branch_labels = None
depends_on = None

COLUMNS = {
    'requests': [('max_output_tokens', sa.Integer()), ('estimated_input_tokens', sa.Integer()),
                 ('tools_requested', sa.Boolean()), ('structured_output_requested', sa.Boolean()),
                 ('streamed', sa.Boolean()), ('cache_state', sa.String(32)),
                 ('outcome', sa.String(32)), ('first_output_ms', sa.Float()),
                 ('quota_scope', sa.String(40))],
    'attempts': [('reserved_tokens', sa.Integer()), ('app_accounted_tokens', sa.Integer()),
                 ('provider_accounted_tokens', sa.Integer()), ('trusted_total_tokens', sa.Integer())],
}


def upgrade():
    # 0001 uses live Base.metadata, so fresh databases may have the fields.
    inspector = sa.inspect(op.get_bind())
    for table, columns in COLUMNS.items():
        existing = {c['name']: c for c in inspector.get_columns(table)}
        for name, typ in columns:
            if name not in existing:
                op.add_column(table, sa.Column(name, typ, nullable=True))
            else:
                col = existing[name]
                if not (col['nullable'] and isinstance(col['type'], type(typ)) and
                        getattr(col['type'], 'length', None) == getattr(typ, 'length', None)):
                    raise RuntimeError('Unexpected existing observability column: ' + table + '.' + name)


def downgrade():
    if op.get_bind().dialect.name != 'sqlite':
        raise RuntimeError('Use a forward migration or verified backup; downgrade loses telemetry')
    for table, columns in COLUMNS.items():
        with op.batch_alter_table(table) as batch:
            for name, _ in columns:
                batch.drop_column(name)
