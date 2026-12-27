from alembic import op
import sqlalchemy as sa


revision = "20261224_0005"
down_revision = "20261224_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "core_decision_submissions",
        sa.Column("submission_id", sa.String(length=36), primary_key=True),
        sa.Column("audit_record_id", sa.String(length=36), nullable=False),
        sa.Column("request_id", sa.String(length=36), nullable=False),
        sa.Column("claim_id", sa.String(length=255), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("payable_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("remarks", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "reconciliation_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "core_reference_number",
            sa.String(length=255),
            nullable=True,
        ),
        sa.Column("core_status", sa.String(length=64), nullable=True),
        sa.Column("core_payable_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_owner", sa.String(length=255), nullable=True),
        sa.Column("lease_token", sa.String(length=36), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'submitted', 'failed', 'blocked')",
            name="ck_core_decision_submissions_status",
        ),
        sa.UniqueConstraint(
            "audit_record_id",
            name="uq_core_decision_submissions_audit_record",
        ),
        sa.UniqueConstraint(
            "request_id",
            name="uq_core_decision_submissions_request_id",
        ),
    )
    op.create_index(
        "ix_core_decision_submissions_claim_id",
        "core_decision_submissions",
        ["claim_id"],
    )
    op.create_index(
        "ix_core_decision_submissions_lease_expires_at",
        "core_decision_submissions",
        ["lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_core_decision_submissions_lease_expires_at",
        table_name="core_decision_submissions",
    )
    op.drop_index(
        "ix_core_decision_submissions_claim_id",
        table_name="core_decision_submissions",
    )
    op.drop_table("core_decision_submissions")
