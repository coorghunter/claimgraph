from alembic import op
import sqlalchemy as sa


revision = "20261224_0008"
down_revision = "20261224_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "claim_jobs",
        "policy_number",
        existing_type=sa.String(length=255),
        nullable=True,
    )


def downgrade() -> None:
    op.execute(
        "UPDATE claim_jobs SET policy_number = '' "
        "WHERE policy_number IS NULL"
    )
    op.alter_column(
        "claim_jobs",
        "policy_number",
        existing_type=sa.String(length=255),
        nullable=False,
    )
