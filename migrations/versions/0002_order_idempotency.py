"""Reserve a key per user and store the original order response."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002_order_idempotency"
down_revision = "0001_phase1"


def upgrade():
    op.create_table(
        "order_idempotency",
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("idempotency_key", sa.String(128, collation="C"), primary_key=True),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("order_id", sa.UUID(), sa.ForeignKey("orders.id")),
        sa.Column("response_body", JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "(order_id IS NULL) = (response_body IS NULL)", name="ck_order_idempotency_result"
        ),
    )


def downgrade():
    op.drop_table("order_idempotency")
