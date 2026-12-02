"""Add tenant-safe relations, delivery rates and updated official prices.

Revision ID: f2a6d9c4b183
Revises: e4b7c9d2a610
"""
from alembic import op
import sqlalchemy as sa


revision = "f2a6d9c4b183"
down_revision = "e4b7c9d2a610"
branch_labels = None
depends_on = None


OLD_PRICES = {"basic": 1990, "professional": 3900, "premium": 4900}
NEW_PRICES = {"basic": 2000, "professional": 3000, "premium": 5000}


def upgrade():
    bind = op.get_bind()
    product_mismatches = bind.execute(sa.text(
        "SELECT product.id FROM product "
        "JOIN category ON category.id = product.category_id "
        "WHERE product.restaurant_id != category.restaurant_id LIMIT 10"
    )).scalars().all()
    payment_mismatches = bind.execute(sa.text(
        "SELECT payment.id FROM payment "
        "JOIN subscription ON subscription.id = payment.subscription_id "
        "WHERE payment.restaurant_id != subscription.restaurant_id LIMIT 10"
    )).scalars().all()
    if product_mismatches or payment_mismatches:
        raise RuntimeError(
            "Migração cancelada sem alterações: foram encontrados vínculos entre "
            f"restaurantes distintos (produtos {product_mismatches}; "
            f"pagamentos {payment_mismatches}). Corrija-os após análise."
        )

    op.create_table(
        "delivery_rate",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Integer(), nullable=False),
        sa.Column("city", sa.String(length=100), nullable=False),
        sa.Column("city_key", sa.String(length=100), nullable=False),
        sa.Column("state", sa.String(length=2), nullable=False),
        sa.Column("fee_cents", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurant.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "restaurant_id", "city_key", "state",
            name="uq_delivery_rate_restaurant_city_state",
        ),
    )
    op.create_index(
        "ix_delivery_rate_restaurant_id", "delivery_rate", ["restaurant_id"],
    )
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

    op.create_index(
        "uq_category_id_restaurant",
        "category",
        ["id", "restaurant_id"],
        unique=True,
    )
    with op.batch_alter_table("product") as batch_op:
        batch_op.create_foreign_key(
            "fk_product_category_tenant",
            "category",
            ["category_id", "restaurant_id"],
            ["id", "restaurant_id"],
        )
    op.create_index(
        "uq_subscription_id_restaurant",
        "subscription",
        ["id", "restaurant_id"],
        unique=True,
    )
    with op.batch_alter_table("payment") as batch_op:
        batch_op.create_foreign_key(
            "fk_payment_subscription_tenant",
            "subscription",
            ["subscription_id", "restaurant_id"],
            ["id", "restaurant_id"],
        )
    with op.batch_alter_table("audit_log") as batch_op:
        batch_op.add_column(sa.Column("restaurant_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_audit_log_restaurant_id", "restaurant", ["restaurant_id"], ["id"],
        )
        batch_op.create_index("ix_audit_log_restaurant_id", ["restaurant_id"])
    with op.batch_alter_table("order") as batch_op:
        batch_op.add_column(sa.Column("delivery_city", sa.String(length=100), nullable=True))
        batch_op.add_column(sa.Column("delivery_state", sa.String(length=2), nullable=True))
        batch_op.add_column(sa.Column(
            "delivery_fee_status", sa.String(length=20), nullable=False,
            server_default="confirmed",
        ))

    for slug, price in NEW_PRICES.items():
        bind.execute(
            sa.text("UPDATE plan SET price_cents = :price WHERE slug = :slug"),
            {"price": price, "slug": slug},
        )


def downgrade():
    bind = op.get_bind()
    for slug, old_price in OLD_PRICES.items():
        bind.execute(
            sa.text(
                "UPDATE plan SET price_cents = :old_price "
                "WHERE slug = :slug AND price_cents = :new_price"
            ),
            {"old_price": old_price, "new_price": NEW_PRICES[slug], "slug": slug},
        )

    with op.batch_alter_table("order") as batch_op:
        batch_op.drop_column("delivery_fee_status")
        batch_op.drop_column("delivery_state")
        batch_op.drop_column("delivery_city")
    with op.batch_alter_table("audit_log") as batch_op:
        batch_op.drop_index("ix_audit_log_restaurant_id")
        batch_op.drop_constraint("fk_audit_log_restaurant_id", type_="foreignkey")
        batch_op.drop_column("restaurant_id")
    with op.batch_alter_table("payment") as batch_op:
        batch_op.drop_constraint("fk_payment_subscription_tenant", type_="foreignkey")
    op.drop_index(
        "uq_subscription_id_restaurant", table_name="subscription",
    )
    with op.batch_alter_table("product") as batch_op:
        batch_op.drop_constraint("fk_product_category_tenant", type_="foreignkey")
    op.drop_index("uq_category_id_restaurant", table_name="category")
    op.drop_index("ix_delivery_rate_restaurant_id", table_name="delivery_rate")
    op.drop_table("delivery_rate")
    op.drop_index(
        "ix_login_rate_limit_window_started_at", table_name="login_rate_limit",
    )
    op.drop_table("login_rate_limit")
