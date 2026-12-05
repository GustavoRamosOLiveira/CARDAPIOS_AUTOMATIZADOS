"""Enforce tenant ownership across dependent records.

Revision ID: f8d3c91a6b27
Revises: a84d2f6c1e39
"""
from alembic import op
import sqlalchemy as sa


revision = "f8d3c91a6b27"
down_revision = "a84d2f6c1e39"
branch_labels = None
depends_on = None


def _assert_existing_data_is_consistent(bind):
    if op.get_context().as_sql:
        return
    mismatches = {
        "product/category": bind.execute(sa.text(
            "SELECT COUNT(*) FROM product p "
            "JOIN category c ON c.id = p.category_id "
            "WHERE p.restaurant_id <> c.restaurant_id"
        )).scalar_one(),
        "payment/subscription": bind.execute(sa.text(
            "SELECT COUNT(*) FROM payment p "
            "JOIN subscription s ON s.id = p.subscription_id "
            "WHERE p.restaurant_id <> s.restaurant_id"
        )).scalar_one(),
    }
    if bind.dialect.name == "sqlite":
        violations = bind.exec_driver_sql(
            "PRAGMA foreign_key_check",
        ).fetchmany(1)
        if violations:
            raise RuntimeError(
                "A migração foi interrompida: o SQLite já contém violações "
                "de chave estrangeira. Nenhum registro foi alterado."
            )
    inconsistent = {
        relation: count for relation, count in mismatches.items() if count
    }
    if inconsistent:
        counts = ", ".join(
            f"{relation}={count}" for relation, count in inconsistent.items()
        )
        raise RuntimeError(
            "A migração foi interrompida por vínculos entre restaurantes "
            f"inconsistentes ({counts}). Nenhum registro foi alterado."
        )


def upgrade():
    bind = op.get_bind()
    _assert_existing_data_is_consistent(bind)

    op.create_index(
        "uq_category_restaurant_id_id",
        "category",
        ["restaurant_id", "id"],
        unique=True,
    )
    op.create_index(
        "uq_subscription_restaurant_id_id",
        "subscription",
        ["restaurant_id", "id"],
        unique=True,
    )
    with op.batch_alter_table("product") as batch_op:
        batch_op.create_foreign_key(
            "fk_product_restaurant_category",
            "category",
            ["restaurant_id", "category_id"],
            ["restaurant_id", "id"],
        )
    with op.batch_alter_table("payment") as batch_op:
        batch_op.create_foreign_key(
            "fk_payment_restaurant_subscription",
            "subscription",
            ["restaurant_id", "subscription_id"],
            ["restaurant_id", "id"],
        )


def downgrade():
    with op.batch_alter_table("payment") as batch_op:
        batch_op.drop_constraint(
            "fk_payment_restaurant_subscription",
            type_="foreignkey",
        )
    with op.batch_alter_table("product") as batch_op:
        batch_op.drop_constraint(
            "fk_product_restaurant_category",
            type_="foreignkey",
        )
    op.drop_index(
        "uq_subscription_restaurant_id_id",
        table_name="subscription",
    )
    op.drop_index(
        "uq_category_restaurant_id_id",
        table_name="category",
    )
