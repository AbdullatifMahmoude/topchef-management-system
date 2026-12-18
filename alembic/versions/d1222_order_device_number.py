"""Allow a separate terminal prefix for each ordering browser."""

import sqlalchemy as sa
from alembic import op

revision = "d1222orderdevice"
down_revision = "d1221dropwhatsapp"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("orders", "order_number", existing_type=sa.String(20), type_=sa.String(48))


def downgrade():
    # PostgreSQL rejects narrowing while a device-prefixed number would not fit.
    op.alter_column("orders", "order_number", existing_type=sa.String(48), type_=sa.String(20))
