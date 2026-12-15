"""Add bounded client report history and schedule settings."""
from alembic import op
import sqlalchemy as sa
revision='0006_scheduled_reports'
down_revision='0005_budget_notifications'
branch_labels=None
depends_on=None

def upgrade():
    from gateway.db import ReportSettings, ClientReport
    for table in (ReportSettings.__table__,ClientReport.__table__):
        table.create(op.get_bind(),checkfirst=True)
    unique=sa.inspect(op.get_bind()).get_unique_constraints('client_reports')
    if not any(set(c['column_names'])=={'app_id','dedup_key'} for c in unique):
        raise RuntimeError('Missing report uniqueness constraint')

def downgrade():
    if op.get_bind().dialect.name!='sqlite':
        raise RuntimeError('Use a forward migration or verified backup; downgrade loses reports')
    op.drop_table('client_reports');op.drop_table('report_settings')
