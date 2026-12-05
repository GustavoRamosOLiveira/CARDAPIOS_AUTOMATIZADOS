"""Add combos, reusable add-on groups, and product availability."""
from alembic import op
import sqlalchemy as sa


revision = "c42e7a19b603"
down_revision = "d31a9e8c2f70"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("product", sa.Column("is_available", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_table(
        "addon_group",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("restaurant_id", sa.Integer(), sa.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("description", sa.String(250), nullable=False, server_default=""),
        sa.Column("min_choices", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_choices", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("min_choices >= 0 AND max_choices >= min_choices AND max_choices <= 20", name="ck_addon_group_choice_limits"),
    )
    op.create_index("ix_addon_group_restaurant_id", "addon_group", ["restaurant_id"])
    with op.batch_alter_table("product_addon") as batch:
        batch.alter_column("product_id", existing_type=sa.Integer(), nullable=True)
        batch.add_column(sa.Column("group_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_product_addon_group", "addon_group", ["group_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_product_addon_group_id", ["group_id"])
    op.create_table(
        "addon_group_product",
        sa.Column("group_id", sa.Integer(), sa.ForeignKey("addon_group.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("product.id", ondelete="CASCADE"), primary_key=True),
    )
    op.create_index("ix_addon_group_product_product_id", "addon_group_product", ["product_id"])
    op.create_table(
        "combo",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("restaurant_id", sa.Integer(), sa.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False),
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("category.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.String(500), nullable=False, server_default=""),
        sa.Column("image_url", sa.String(500), nullable=False, server_default=""),
        sa.Column("reference_price_cents", sa.Integer(), nullable=True),
        sa.Column("price_cents", sa.Integer(), nullable=False),
        sa.Column("is_available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["restaurant_id", "category_id"], ["category.restaurant_id", "category.id"], name="fk_combo_restaurant_category"),
        sa.CheckConstraint("price_cents > 0", name="ck_combo_price_positive"),
        sa.CheckConstraint("reference_price_cents IS NULL OR reference_price_cents >= price_cents", name="ck_combo_reference_price_valid"),
    )
    op.create_index("ix_combo_restaurant_id", "combo", ["restaurant_id"])
    op.create_index("ix_combo_category_id", "combo", ["category_id"])
    op.create_table(
        "combo_item",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("combo_id", sa.Integer(), sa.ForeignKey("combo.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("product.id"), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint("quantity BETWEEN 1 AND 99", name="ck_combo_item_quantity"),
    )
    op.create_index("ix_combo_item_combo_id", "combo_item", ["combo_id"])
    op.create_index("ix_combo_item_product_id", "combo_item", ["product_id"])


def downgrade():
    op.drop_index("ix_combo_item_product_id", table_name="combo_item")
    op.drop_index("ix_combo_item_combo_id", table_name="combo_item")
    op.drop_table("combo_item")
    op.drop_index("ix_combo_category_id", table_name="combo")
    op.drop_index("ix_combo_restaurant_id", table_name="combo")
    op.drop_table("combo")
    op.drop_index("ix_addon_group_product_product_id", table_name="addon_group_product")
    op.drop_table("addon_group_product")
    # Remove the group FK before dropping its table; legacy add-ons remain intact.
    op.execute("DELETE FROM product_addon WHERE group_id IS NOT NULL")
    with op.batch_alter_table("product_addon") as batch:
        batch.drop_index("ix_product_addon_group_id")
        batch.drop_constraint("fk_product_addon_group", type_="foreignkey")
        batch.drop_column("group_id")
        batch.alter_column("product_id", existing_type=sa.Integer(), nullable=False)
    op.drop_index("ix_addon_group_restaurant_id", table_name="addon_group")
    op.drop_table("addon_group")
    op.drop_column("product", "is_available")
