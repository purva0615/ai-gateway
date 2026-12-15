"""Initial schema for the portfolio release."""
from alembic import op
from gateway.db import Base
revision='0001_initial'
down_revision=None
branch_labels=None
depends_on=None
# Initial schema only. Freeze this snapshot or generate explicit future migrations before changing models.
def upgrade(): Base.metadata.create_all(op.get_bind())
def downgrade(): Base.metadata.drop_all(op.get_bind())
