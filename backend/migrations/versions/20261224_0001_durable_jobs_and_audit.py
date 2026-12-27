from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261224_0001"
down_revision = None
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.create_table(
        "claim_jobs",
        sa.Column("job_id", sa.String(length=36), primary_key=True),
        sa.Column("claim_id", sa.String(length=255), nullable=False),
        sa.Column("policy_number", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("request_payload", postgresql.JSONB(), nullable=False),
        sa.Column("result_payload", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "completed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("processing_error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'ready', 'failed')",
            name="ck_claim_jobs_status",
        ),
    )
    op.create_index(
        "ix_claim_jobs_claim_id",
        "claim_jobs",
        ["claim_id"],
    )
    op.create_table(
        "claim_review_audit",
        sa.Column(
            "sequence_id",
            sa.Integer(),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("record_id", sa.String(length=36), nullable=False),
        sa.Column("claim_id", sa.String(length=255), nullable=False),
        sa.Column("reviewer_id", sa.String(length=255), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "automated_recommendation",
            sa.String(length=32),
            nullable=False,
        ),
        sa.Column(
            "overrides_automated_recommendation",
            sa.Boolean(),
            nullable=False,
        ),
        sa.UniqueConstraint("record_id", name="uq_claim_review_audit_record"),
    )
    op.create_index(
        "ix_claim_review_audit_claim_id",
        "claim_review_audit",
        ["claim_id"],
    )
    op.execute(
        """
        CREATE FUNCTION reject_claim_review_audit_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'claim review audit is append-only';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER claim_review_audit_no_mutation
        BEFORE UPDATE OR DELETE ON claim_review_audit
        FOR EACH ROW
        EXECUTE FUNCTION reject_claim_review_audit_mutation();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER claim_review_audit_no_mutation ON claim_review_audit"
    )
    op.execute("DROP FUNCTION reject_claim_review_audit_mutation()")
    op.drop_index(
        "ix_claim_review_audit_claim_id",
        table_name="claim_review_audit",
    )
    op.drop_table("claim_review_audit")
    op.drop_index("ix_claim_jobs_claim_id", table_name="claim_jobs")
    op.drop_table("claim_jobs")
