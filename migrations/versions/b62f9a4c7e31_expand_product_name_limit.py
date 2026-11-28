"""Expand product names to 255 characters.

Revision ID: b62f9a4c7e31
Revises: e4b7c9d2a610
"""
from alembic import op
import sqlalchemy as sa


revision = "b62f9a4c7e31"
down_revision = "e4b7c9d2a610"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("product") as batch_op:
        batch_op.alter_column(
            "name",
            existing_type=sa.String(length=120),
            type_=sa.String(length=255),
            existing_nullable=False,
        )


def downgrade():
    has_long_name = op.get_bind().execute(sa.text(
        "SELECT id FROM product WHERE length(name) > 120 LIMIT 1"
    )).first()
    if has_long_name:
        raise RuntimeError(
            "Não é possível reduzir nomes de produtos para 120 caracteres: "
            "há produtos existentes mais longos. Nenhum dado foi alterado."
        )
    with op.batch_alter_table("product") as batch_op:
        batch_op.alter_column(
            "name",
            existing_type=sa.String(length=255),
            type_=sa.String(length=120),
            existing_nullable=False,
        )
