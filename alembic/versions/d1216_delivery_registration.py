"""Persist email verification and administrator decisions for captain registrations."""

import sqlalchemy as sa

from alembic import op

revision = "d1216deliveryreg"
down_revision = "d1214deliveryready"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "delivery_registrations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("email", sa.String(200), nullable=False),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("phone", sa.String(15), nullable=False),
        sa.Column("password_hash", sa.String(255)),
        sa.Column("code_hash", sa.String(64)),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("verified_at", sa.DateTime()),
        sa.Column("decided_at", sa.DateTime()),
        sa.Column("decided_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id")),
    )
    op.create_index("ix_delivery_registration_review", "delivery_registrations", ["status", "verified_at", "id"])


def downgrade():
    op.drop_index("ix_delivery_registration_review", table_name="delivery_registrations")
    op.drop_table("delivery_registrations")
