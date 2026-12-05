"""Allow audited manual payment records without a provider identifier."""
from alembic import op
import sqlalchemy as sa


revision = "f4a91c2d7e60"
down_revision = "b4d6e8f20a31"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("payment") as batch_op:
        batch_op.alter_column(
            "provider_id", existing_type=sa.String(length=100), nullable=True,
        )


def downgrade():
    connection = op.get_bind()
    rows = connection.execute(
        sa.text("SELECT id FROM payment WHERE provider_id IS NULL")
    ).fetchall()
    for row in rows:
        connection.execute(
            sa.text("UPDATE payment SET provider_id = :provider_id WHERE id = :payment_id"),
            {"provider_id": f"manual-downgrade:{row[0]}", "payment_id": row[0]},
        )
    with op.batch_alter_table("payment") as batch_op:
        batch_op.alter_column(
            "provider_id", existing_type=sa.String(length=100), nullable=False,
        )
