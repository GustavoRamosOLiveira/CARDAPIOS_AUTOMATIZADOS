"""Add per-city and neighborhood delivery rates.

Revision ID: c6e2a1b9d407
Revises: d14f8c7a6b22
"""
from alembic import op
import sqlalchemy as sa


revision = "c6e2a1b9d407"
down_revision = "d14f8c7a6b22"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "delivery_city",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("default_fee_cents", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "length(trim(name)) > 0", name="ck_delivery_city_name_nonblank",
        ),
        sa.CheckConstraint(
            "default_fee_cents >= 0",
            name="ck_delivery_city_default_fee_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurant.id"], ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "restaurant_id", "name", name="uq_delivery_city_restaurant_name",
        ),
    )
    op.create_table(
        "delivery_neighborhood",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("city_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("fee_cents", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "length(trim(name)) > 0",
            name="ck_delivery_neighborhood_name_nonblank",
        ),
        sa.CheckConstraint(
            "fee_cents IS NULL OR fee_cents >= 0",
            name="ck_delivery_neighborhood_fee_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["city_id"], ["delivery_city.id"], ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "city_id", "name", name="uq_delivery_neighborhood_city_name",
        ),
    )
    op.create_index(
        "ix_delivery_city_restaurant_id", "delivery_city", ["restaurant_id"],
    )
    op.create_index(
        "ix_delivery_neighborhood_city_id",
        "delivery_neighborhood",
        ["city_id"],
    )
    op.add_column("order", sa.Column("delivery_city", sa.String(100), nullable=True))
    op.add_column(
        "order", sa.Column("delivery_neighborhood", sa.String(100), nullable=True),
    )


def downgrade():
    bind = op.get_bind()
    configured_rates = bind.execute(
        sa.text("SELECT id FROM delivery_city LIMIT 1"),
    ).first()
    if configured_rates:
        raise RuntimeError(
            "Não é possível remover as taxas de entrega já cadastradas. "
            "Exporte os dados antes de reverter esta migration."
        )

    historical_locations = bind.execute(sa.text(
        'SELECT id FROM "order" '
        "WHERE delivery_city IS NOT NULL OR delivery_neighborhood IS NOT NULL LIMIT 1"
    )).first()
    if historical_locations:
        raise RuntimeError(
            "Não é possível remover os locais históricos já registrados nos pedidos."
        )

    op.drop_column("order", "delivery_neighborhood")
    op.drop_column("order", "delivery_city")
    op.drop_index(
        "ix_delivery_neighborhood_city_id", table_name="delivery_neighborhood",
    )
    op.drop_index("ix_delivery_city_restaurant_id", table_name="delivery_city")
    op.drop_table("delivery_neighborhood")
    op.drop_table("delivery_city")
