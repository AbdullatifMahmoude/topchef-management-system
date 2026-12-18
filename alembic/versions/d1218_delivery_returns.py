"""Track failed delivery attempts and physical returns."""

import sqlalchemy as sa

from alembic import op

revision = "d1218deliveryreturn"
down_revision = "d1218riderremit"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("orders", sa.Column("delivery_attempt", sa.Integer(), nullable=False, server_default="1"))
    op.create_table(
        "delivery_returns",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("rider_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("returned_at", sa.DateTime(timezone=True)),
        sa.Column("returned_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.UniqueConstraint("order_id", "attempt", name="uq_delivery_return_attempt"),
    )
    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE public.delivery_returns ENABLE ROW LEVEL SECURITY")
        op.execute("REVOKE ALL ON TABLE public.delivery_returns FROM PUBLIC")
        op.execute("""DO $$ DECLARE client_role text; BEGIN
            FOR client_role IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated') LOOP
                EXECUTE format('REVOKE ALL ON TABLE public.delivery_returns FROM %I', client_role);
            END LOOP;
        END; $$""")
    op.create_index("ix_delivery_returns_rider_id", "delivery_returns", ["rider_id"])


def downgrade():
    op.drop_table("delivery_returns")
    op.drop_column("orders", "delivery_attempt")
