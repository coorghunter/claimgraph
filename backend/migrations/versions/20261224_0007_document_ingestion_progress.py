from alembic import op
import sqlalchemy as sa


revision = "20261224_0007"
down_revision = "20261224_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "claim_jobs",
        sa.Column(
            "attempt_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "claim_jobs",
        sa.Column(
            "progress_stage",
            sa.String(length=64),
            nullable=False,
            server_default="queued",
        ),
    )
    op.add_column(
        "claim_jobs",
        sa.Column(
            "progress_completed",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "claim_jobs",
        sa.Column(
            "progress_total",
            sa.Integer(),
            nullable=False,
            server_default="5",
        ),
    )


def downgrade() -> None:
    op.drop_column("claim_jobs", "progress_total")
    op.drop_column("claim_jobs", "progress_completed")
    op.drop_column("claim_jobs", "progress_stage")
    op.drop_column("claim_jobs", "attempt_count")
