"""Associate a captain account with the approved delivery registration."""

import sqlalchemy as sa

from alembic import op

revision = "d1219deliveryregidentity"
down_revision = "d1218deliveryreturn"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("LOCK TABLE delivery_registrations IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM delivery_registrations) THEN
            RAISE EXCEPTION 'Delivery registration cutover requires preserving existing registration records';
        END IF;
    END; $$""")
    op.add_column("users", sa.Column("delivery_registration_id", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_users_delivery_registration_id", "users", ["delivery_registration_id"])
    op.drop_table("delivery_registrations")


def downgrade():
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
    op.drop_constraint("uq_users_delivery_registration_id", "users", type_="unique")
    op.drop_column("users", "delivery_registration_id")
