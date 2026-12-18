"""Record when the cashier marks a delivery order ready."""

import sqlalchemy as sa

from alembic import op

revision = "d1214deliveryready"
down_revision = "b1118guestaddr"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("orders", sa.Column("delivery_ready_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("orders", "delivery_ready_at")
