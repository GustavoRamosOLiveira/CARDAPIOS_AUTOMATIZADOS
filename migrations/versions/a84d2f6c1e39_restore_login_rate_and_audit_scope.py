"""Restore login throttling and restaurant-scoped audit records.

Revision ID: a84d2f6c1e39
Revises: c6e2a1b9d407
"""
from alembic import op
import sqlalchemy as sa


revision = "a84d2f6c1e39"
down_revision = "c6e2a1b9d407"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "login_rate_limit",
        sa.Column("ip_hash", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("ip_hash"),
    )
    op.create_index(
        "ix_login_rate_limit_window_started_at",
        "login_rate_limit",
        ["window_started_at"],
    )
    with op.batch_alter_table("audit_log") as batch_op:
        batch_op.add_column(sa.Column("restaurant_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_audit_log_restaurant_id", "restaurant", ["restaurant_id"], ["id"],
        )
        batch_op.create_index("ix_audit_log_restaurant_id", ["restaurant_id"])


def downgrade():
    with op.batch_alter_table("audit_log") as batch_op:
        batch_op.drop_index("ix_audit_log_restaurant_id")
        batch_op.drop_constraint("fk_audit_log_restaurant_id", type_="foreignkey")
        batch_op.drop_column("restaurant_id")
    op.drop_index(
        "ix_login_rate_limit_window_started_at", table_name="login_rate_limit",
    )
    op.drop_table("login_rate_limit")
