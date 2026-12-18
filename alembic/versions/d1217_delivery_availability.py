"""Share captain work availability with the restaurant."""

import sqlalchemy as sa

from alembic import op

revision = "d1217deliveryavail"
down_revision = "d1216deliveryreg"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("delivery_availability", sa.String(8), server_default="offline", nullable=False))


def downgrade():
    op.drop_column("users", "delivery_availability")
