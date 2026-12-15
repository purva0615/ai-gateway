"""Add application-scoped warning settings and history."""
from alembic import op
import sqlalchemy as sa
revision='0005_budget_notifications'
down_revision='0004_observability'
branch_labels=None
depends_on=None

def upgrade():
    # Initial migration uses live metadata; fresh databases may already contain these tables.
    from gateway.db import BudgetSettings, BudgetNotification
    for table in (BudgetSettings.__table__, BudgetNotification.__table__):
        table.create(op.get_bind(),checkfirst=True)
    inspector=sa.inspect(op.get_bind())
    unique=inspector.get_unique_constraints('budget_notifications')
    if not any(set(c['column_names'])=={'app_id','window','window_key'} for c in unique):
        raise RuntimeError('Missing budget notification uniqueness constraint')

def downgrade():
    if op.get_bind().dialect.name!='sqlite':
        raise RuntimeError('Use a forward migration or verified backup; downgrade loses notification history')
    op.drop_table('budget_notifications')
    op.drop_table('budget_settings')
