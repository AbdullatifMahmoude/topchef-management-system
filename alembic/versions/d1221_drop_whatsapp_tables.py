"""Drop unused WhatsApp tables and columns."""

import sqlalchemy as sa

from alembic import op

revision = "d1221dropwhatsapp"
down_revision = "d1220productimages"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("whatsapp_outbox")
    op.drop_table("whatsapp_conversations")
    op.drop_table("whatsapp_inbound_messages")
    op.drop_table("whatsapp_order_subscriptions")
    op.drop_column("orders", "whatsapp_initial_contact_allowed")
    op.drop_column("customers", "whatsapp_failure_reason")
    op.drop_column("customers", "whatsapp_checked_at")
    op.drop_column("customers", "whatsapp_consent_at")
    op.drop_column("customers", "whatsapp_status")


def downgrade():
    op.add_column("customers", sa.Column("whatsapp_status", sa.String(20), nullable=False, server_default="unknown"))
    op.add_column("customers", sa.Column("whatsapp_consent_at", sa.DateTime(), nullable=True))
    op.add_column("customers", sa.Column("whatsapp_checked_at", sa.DateTime(), nullable=True))
    op.add_column("customers", sa.Column("whatsapp_failure_reason", sa.String(255), nullable=True))
    op.add_column(
        "orders",
        sa.Column("whatsapp_initial_contact_allowed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    op.create_table(
        "whatsapp_order_subscriptions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("whatsapp_phone", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("activated_at", sa.DateTime(), nullable=False),
        sa.Column("last_customer_message_at", sa.DateTime(), nullable=False),
        sa.Column("service_window_expires_at", sa.DateTime(), nullable=False),
        sa.Column("stopped_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("order_id", name="uq_whatsapp_subscription_order"),
    )
    op.create_index("ix_whatsapp_order_subscriptions_order_id", "whatsapp_order_subscriptions", ["order_id"])
    op.create_index("ix_whatsapp_order_subscriptions_customer_id", "whatsapp_order_subscriptions", ["customer_id"])
    op.create_index("ix_whatsapp_order_subscriptions_phone", "whatsapp_order_subscriptions", ["whatsapp_phone"])
    op.create_index("ix_whatsapp_order_subscriptions_status", "whatsapp_order_subscriptions", ["status"])
    op.create_index("ix_whatsapp_order_subscriptions_window", "whatsapp_order_subscriptions", ["service_window_expires_at"])

    op.create_table(
        "whatsapp_inbound_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("meta_message_id", sa.String(255), nullable=False),
        sa.Column("whatsapp_phone", sa.String(20), nullable=False),
        sa.Column("message_type", sa.String(30), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("button_payload", sa.String(255), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.Column("processing_result", sa.String(255), nullable=True),
    )
    op.create_index("ix_whatsapp_inbound_message_id", "whatsapp_inbound_messages", ["meta_message_id"], unique=True)
    op.create_index("ix_whatsapp_inbound_phone", "whatsapp_inbound_messages", ["whatsapp_phone"])

    op.create_table(
        "whatsapp_conversations",
        sa.Column("whatsapp_phone", sa.String(20), primary_key=True),
        sa.Column("state", sa.String(50), nullable=False, server_default="idle"),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_whatsapp_conversations_expires_at", "whatsapp_conversations", ["expires_at"])

    op.create_table(
        "whatsapp_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_key", sa.String(64), nullable=False, unique=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="SET NULL"), nullable=True),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("template_name", sa.String(512), nullable=False),
        sa.Column("message_text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("meta_message_id", sa.String(255), nullable=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("template_parameters", sa.Text(), nullable=True),
        sa.Column("button_payloads", sa.Text(), nullable=True),
        sa.Column("delivery_status", sa.String(20), nullable=True),
        sa.Column("delivery_updated_at", sa.DateTime(), nullable=True),
        sa.Column("delivery_error", sa.Text(), nullable=True),
        sa.Column("message_type", sa.String(20), nullable=False, server_default="template"),
        sa.Column("interactive_payload", sa.Text(), nullable=True),
        sa.Column("service_window_expires_at", sa.DateTime(), nullable=True),
        sa.Column("subscription_id", sa.Integer(), sa.ForeignKey("whatsapp_order_subscriptions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("skip_reason", sa.String(255), nullable=True),
    )
    op.create_index("ix_whatsapp_outbox_event_key", "whatsapp_outbox", ["event_key"], unique=True)
    op.create_index("ix_whatsapp_outbox_order_id", "whatsapp_outbox", ["order_id"])
    op.create_index("ix_whatsapp_outbox_status", "whatsapp_outbox", ["status"])
    op.create_index("ix_whatsapp_outbox_next_attempt_at", "whatsapp_outbox", ["next_attempt_at"])
    op.create_index("ix_whatsapp_outbox_meta_message_id", "whatsapp_outbox", ["meta_message_id"], unique=True)
    op.create_index("ix_whatsapp_outbox_customer_id", "whatsapp_outbox", ["customer_id"])
    op.create_index("ix_whatsapp_outbox_subscription_id", "whatsapp_outbox", ["subscription_id"])
