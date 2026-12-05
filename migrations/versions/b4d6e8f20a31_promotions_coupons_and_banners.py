"""Add coupons, scheduled promotions, and menu banners."""
from alembic import op
import sqlalchemy as sa


revision = "b4d6e8f20a31"
down_revision = "e7a2c4d91f30"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    duplicate_codes = bind.execute(sa.text(
        "SELECT restaurant_id, lower(code) FROM coupon "
        "GROUP BY restaurant_id, lower(code) HAVING count(*) > 1 LIMIT 1"
    )).first()
    if duplicate_codes:
        raise RuntimeError(
            "Cannot add case-insensitive coupon uniqueness while a restaurant has duplicate codes differing only by case. "
            "Resolve the duplicate codes first; no coupon rows were modified."
        )

    coupon_columns = [
        sa.Column("name", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("description", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("discount_type", sa.String(length=12), nullable=False, server_default="percent"),
        sa.Column("discount_value", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("minimum_order_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=True),
        sa.Column("uses_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("eligible_product_ids", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("eligible_category_ids", sa.Text(), nullable=False, server_default="[]"),
    ]
    for column in coupon_columns:
        op.add_column("coupon", column)
    op.execute(sa.text("UPDATE coupon SET discount_value = discount_percent"))
    with op.batch_alter_table("coupon") as batch:
        batch.create_check_constraint("ck_coupon_discount_type", "discount_type IN ('percent', 'fixed')")
        batch.create_check_constraint("ck_coupon_legacy_percent", "discount_percent BETWEEN 0 AND 90")
        batch.create_check_constraint("ck_coupon_values_nonnegative", "discount_value >= 0 AND minimum_order_cents >= 0 AND uses_count >= 0")
        batch.create_check_constraint("ck_coupon_max_uses_positive", "max_uses IS NULL OR max_uses > 0")
        batch.create_check_constraint("ck_coupon_percent_value", "discount_type != 'percent' OR discount_value BETWEEN 1 AND 90")
        batch.create_check_constraint("ck_coupon_fixed_value", "discount_type != 'fixed' OR discount_value > 0")
        batch.create_unique_constraint("uq_coupon_restaurant_id_id", ["restaurant_id", "id"])
    op.create_index(
        "uq_coupon_restaurant_code_ci", "coupon",
        ["restaurant_id", sa.text("lower(code)")], unique=True,
    )

    op.create_index(
        "uq_product_restaurant_id_id", "product", ["restaurant_id", "id"], unique=True,
    )
    op.add_column("order", sa.Column("coupon_id", sa.Integer(), nullable=True))
    op.add_column("order", sa.Column("coupon_code", sa.String(length=40), nullable=False, server_default=""))
    op.add_column("order", sa.Column("coupon_use_reserved", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("order") as batch:
        batch.create_foreign_key(
            "fk_order_restaurant_coupon", "coupon",
            ["restaurant_id", "coupon_id"], ["restaurant_id", "id"],
        )
    op.create_index("ix_order_restaurant_coupon_status", "order", ["restaurant_id", "coupon_id", "status"])

    op.create_table(
        "promotion",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("restaurant_id", sa.Integer(), sa.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("product_id", sa.Integer(), nullable=True),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("discount_type", sa.String(length=16), nullable=False),
        sa.Column("discount_value", sa.Integer(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(["restaurant_id", "product_id"], ["product.restaurant_id", "product.id"], name="fk_promotion_restaurant_product"),
        sa.ForeignKeyConstraint(["restaurant_id", "category_id"], ["category.restaurant_id", "category.id"], name="fk_promotion_restaurant_category"),
        sa.CheckConstraint("(product_id IS NULL) != (category_id IS NULL)", name="ck_promotion_one_target"),
        sa.CheckConstraint("discount_type IN ('percent', 'fixed_price')", name="ck_promotion_discount_type"),
        sa.CheckConstraint("discount_value > 0", name="ck_promotion_discount_value_positive"),
        sa.CheckConstraint("ends_at > starts_at", name="ck_promotion_period_order"),
        sa.CheckConstraint("discount_type != 'percent' OR discount_value <= 90", name="ck_promotion_percent_max"),
        sa.CheckConstraint("discount_type != 'fixed_price' OR product_id IS NOT NULL", name="ck_promotion_fixed_product_only"),
    )
    op.create_index("ix_promotion_restaurant_product_period", "promotion", ["restaurant_id", "product_id", "is_active", "starts_at", "ends_at"])
    op.create_index("ix_promotion_restaurant_category_period", "promotion", ["restaurant_id", "category_id", "is_active", "starts_at", "ends_at"])

    op.create_table(
        "promotion_banner",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("restaurant_id", sa.Integer(), sa.ForeignKey("restaurant.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("image_url", sa.String(length=500), nullable=False),
        sa.Column("action_url", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("length(trim(title)) > 0", name="ck_promotion_banner_title_nonblank"),
        sa.CheckConstraint("ends_at IS NULL OR starts_at IS NULL OR ends_at > starts_at", name="ck_promotion_banner_period_order"),
    )
    op.create_index("ix_promotion_banner_restaurant_active_order", "promotion_banner", ["restaurant_id", "is_active", "sort_order", "id"])


def downgrade():
    op.drop_index("ix_promotion_banner_restaurant_active_order", table_name="promotion_banner")
    op.drop_table("promotion_banner")
    op.drop_index("ix_promotion_restaurant_category_period", table_name="promotion")
    op.drop_index("ix_promotion_restaurant_product_period", table_name="promotion")
    op.drop_table("promotion")
    op.drop_index("ix_order_restaurant_coupon_status", table_name="order")
    with op.batch_alter_table("order") as batch:
        batch.drop_constraint("fk_order_restaurant_coupon", type_="foreignkey")
        batch.drop_column("coupon_use_reserved")
        batch.drop_column("coupon_code")
        batch.drop_column("coupon_id")
    op.drop_index("uq_product_restaurant_id_id", table_name="product")
    op.drop_index("uq_coupon_restaurant_code_ci", table_name="coupon")
    with op.batch_alter_table("coupon") as batch:
        batch.drop_constraint("uq_coupon_restaurant_id_id", type_="unique")
        batch.drop_constraint("ck_coupon_fixed_value", type_="check")
        batch.drop_constraint("ck_coupon_percent_value", type_="check")
        batch.drop_constraint("ck_coupon_max_uses_positive", type_="check")
        batch.drop_constraint("ck_coupon_values_nonnegative", type_="check")
        batch.drop_constraint("ck_coupon_legacy_percent", type_="check")
        batch.drop_constraint("ck_coupon_discount_type", type_="check")
        batch.drop_column("eligible_category_ids")
        batch.drop_column("eligible_product_ids")
        batch.drop_column("uses_count")
        batch.drop_column("max_uses")
        batch.drop_column("starts_at")
        batch.drop_column("minimum_order_cents")
        batch.drop_column("discount_value")
        batch.drop_column("discount_type")
        batch.drop_column("description")
        batch.drop_column("name")
