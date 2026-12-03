"""Add a manual subscription due date to restaurants.

Revision ID: d14f8c7a6b22
Revises: b62f9a4c7e31
"""
from alembic import op
import sqlalchemy as sa


revision = "d14f8c7a6b22"
down_revision = "b62f9a4c7e31"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("restaurant") as batch_op:
        batch_op.add_column(sa.Column("subscription_due_date", sa.Date(), nullable=True))


def downgrade():
    has_due_date = op.get_bind().execute(sa.text(
        "SELECT id FROM restaurant WHERE subscription_due_date IS NOT NULL LIMIT 1"
    )).first()
    if has_due_date:
        raise RuntimeError(
            "Não é possível remover as datas de vencimento já registradas. "
            "Limpe essas datas manualmente antes de reverter a migration."
        )
    with op.batch_alter_table("restaurant") as batch_op:
        batch_op.drop_column("subscription_due_date")
