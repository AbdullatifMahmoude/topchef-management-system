"""Store captain remittance requests and link confirmed cash movements."""

import sqlalchemy as sa

from alembic import op

revision = "d1218riderremit"
down_revision = "d1217deliveryavail"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rider_remittances",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("rider_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("request_key", sa.String(36), nullable=False, unique=True),
        sa.Column("amount_piastres", sa.BigInteger(), nullable=False),
        sa.Column("counted_piastres", sa.BigInteger()),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("cashier_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('pending', 'returned', 'confirmed')", name="ck_rider_remittances_status"),
        sa.CheckConstraint("amount_piastres > 0 AND (counted_piastres IS NULL OR counted_piastres >= 0)",
                           name="ck_rider_remittances_amount"),
    )
    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE public.rider_remittances ENABLE ROW LEVEL SECURITY")
        op.execute("REVOKE ALL ON TABLE public.rider_remittances FROM PUBLIC")
        op.execute("""DO $$ DECLARE client_role text; BEGIN
            FOR client_role IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated') LOOP
                EXECUTE format('REVOKE ALL ON TABLE public.rider_remittances FROM %I', client_role);
            END LOOP;
        END; $$""")
    op.create_index("ix_rider_remittances_rider_id", "rider_remittances", ["rider_id"])
    op.create_index("ix_rider_remittances_queue", "rider_remittances", ["status", "id"])
    predicate = sa.text("status IN ('pending', 'returned')")
    op.create_index("ux_rider_remittances_open", "rider_remittances", ["rider_id"], unique=True,
                    postgresql_where=predicate, sqlite_where=predicate)
    op.add_column("order_cash_movements", sa.Column("remittance_id", sa.Integer()))
    op.create_foreign_key("fk_order_cash_movement_remittance", "order_cash_movements", "rider_remittances",
                          ["remittance_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_order_cash_movements_remittance_id", "order_cash_movements", ["remittance_id"])


def downgrade():
    op.drop_index("ix_order_cash_movements_remittance_id", table_name="order_cash_movements")
    op.drop_constraint("fk_order_cash_movement_remittance", "order_cash_movements", type_="foreignkey")
    op.drop_column("order_cash_movements", "remittance_id")
    op.drop_table("rider_remittances")
