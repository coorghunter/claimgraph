from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261224_0006"
down_revision = "20261224_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "claim_review_audit",
        sa.Column(
            "policy_reasoning_payload",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("claim_review_audit", "policy_reasoning_payload")
