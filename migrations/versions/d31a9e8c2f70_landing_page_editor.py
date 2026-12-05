"""Persist landing page draft and published content.

Revision ID: d31a9e8c2f70
Revises: f8d3c91a6b27
"""
from alembic import op
import sqlalchemy as sa


revision = "d31a9e8c2f70"
down_revision = "f8d3c91a6b27"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "landing_page_config",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("draft_json", sa.Text(), nullable=False),
        sa.Column("published_json", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("landing_page_config")
