from alembic import op
import sqlalchemy as sa


revision = "20261224_0004"
down_revision = "20261224_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "claim_jobs",
        sa.Column(
            "rules_version",
            sa.String(length=32),
            nullable=False,
            server_default="m6",
        ),
    )


def downgrade() -> None:
    op.drop_column("claim_jobs", "rules_version")
