"""Persist product order within each category."""
from alembic import op
import sqlalchemy as sa


revision = "d8f2a6c19b40"
down_revision = "c7f2a91d4e60"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "product",
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
    )
    # The prior public query had no explicit product order. IDs give existing
    # rows a stable order that matches their insertion order.
    op.execute("UPDATE product SET sort_order = id")


def downgrade():
    op.drop_column("product", "sort_order")
