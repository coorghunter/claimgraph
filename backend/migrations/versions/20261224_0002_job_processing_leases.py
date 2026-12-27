from alembic import op
import sqlalchemy as sa


revision = "20261224_0002"
down_revision = "20261224_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "claim_jobs",
        sa.Column("lease_owner", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "claim_jobs",
        sa.Column("lease_token", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "claim_jobs",
        sa.Column(
            "lease_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_claim_jobs_lease_expires_at",
        "claim_jobs",
        ["lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_claim_jobs_lease_expires_at",
        table_name="claim_jobs",
    )
    op.drop_column("claim_jobs", "lease_expires_at")
    op.drop_column("claim_jobs", "lease_token")
    op.drop_column("claim_jobs", "lease_owner")
