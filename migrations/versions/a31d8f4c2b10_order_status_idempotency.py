"""Add order workflow status and idempotency key.

Revision ID: a31d8f4c2b10
Revises: 48b99cf6079e
"""
from alembic import op
import sqlalchemy as sa


revision = "a31d8f4c2b10"
down_revision = "48b99cf6079e"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("order") as batch_op:
        batch_op.add_column(sa.Column("idempotency_key", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column(
            "status", sa.String(length=30), nullable=False,
            server_default="Aguardando confirmação",
        ))
        batch_op.create_unique_constraint("uq_order_idempotency_key", ["idempotency_key"])


def downgrade():
    with op.batch_alter_table("order") as batch_op:
        batch_op.drop_constraint("uq_order_idempotency_key", type_="unique")
        batch_op.drop_column("status")
        batch_op.drop_column("idempotency_key")
