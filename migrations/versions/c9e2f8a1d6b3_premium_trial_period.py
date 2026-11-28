"""Add Premium trial timestamps to restaurants.

Revision ID: c9e2f8a1d6b3
Revises: a31d8f4c2b10
"""
from alembic import op
import sqlalchemy as sa


revision = "c9e2f8a1d6b3"
down_revision = "a31d8f4c2b10"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("restaurant") as batch_op:
        batch_op.add_column(sa.Column("trial_started_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    with op.batch_alter_table("restaurant") as batch_op:
        batch_op.drop_column("trial_ends_at")
        batch_op.drop_column("trial_started_at")
