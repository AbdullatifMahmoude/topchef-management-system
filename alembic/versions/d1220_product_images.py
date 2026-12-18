"""Store Cloudinary image references for menu products."""

import sqlalchemy as sa

from alembic import op

revision = "d1220productimages"
down_revision = "d1219deliveryregidentity"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("products", sa.Column("image_url", sa.String(1024), nullable=True))
    op.add_column("products", sa.Column("image_public_id", sa.String(255), nullable=True))


def downgrade():
    op.drop_column("products", "image_public_id")
    op.drop_column("products", "image_url")
