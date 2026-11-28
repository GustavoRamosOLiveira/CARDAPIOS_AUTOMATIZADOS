"""Prevent concurrent open subscriptions for a restaurant.

Revision ID: e4b7c9d2a610
Revises: c9e2f8a1d6b3
"""
from alembic import op
import sqlalchemy as sa


revision = "e4b7c9d2a610"
down_revision = "c9e2f8a1d6b3"
branch_labels = None
depends_on = None

OPEN_STATUSES_SQL = "'pending', 'authorized', 'paused'"


def upgrade():
    bind = op.get_bind()
    duplicates = bind.execute(sa.text(
        "SELECT restaurant_id, COUNT(*) "
        "FROM subscription "
        f"WHERE status IN ({OPEN_STATUSES_SQL}) "
        "GROUP BY restaurant_id HAVING COUNT(*) > 1"
    )).all()
    if duplicates:
        restaurant_ids = ", ".join(str(row[0]) for row in duplicates)
        raise RuntimeError(
            "Não é possível garantir assinatura única; existem restaurantes "
            f"com assinaturas abertas duplicadas: {restaurant_ids}. "
            "Nenhum registro foi alterado."
        )
    op.create_index(
        "uq_subscription_open_per_restaurant",
        "subscription",
        ["restaurant_id"],
        unique=True,
        sqlite_where=sa.text(f"status IN ({OPEN_STATUSES_SQL})"),
        postgresql_where=sa.text(f"status IN ({OPEN_STATUSES_SQL})"),
    )


def downgrade():
    op.drop_index(
        "uq_subscription_open_per_restaurant",
        table_name="subscription",
    )
