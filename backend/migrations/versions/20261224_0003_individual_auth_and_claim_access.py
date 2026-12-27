from alembic import op
import sqlalchemy as sa


revision = "20261224_0003"
down_revision = "20261224_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auth_users",
        sa.Column("user_id", sa.String(length=36), primary_key=True),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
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
        sa.CheckConstraint(
            "role IN ('admin', 'claims_officer')",
            name="ck_auth_users_role",
        ),
        sa.UniqueConstraint("username"),
    )
    op.create_index(
        "ix_auth_users_active_role",
        "auth_users",
        ["is_active", "role"],
    )
    op.create_table(
        "claim_user_access",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("claim_id", sa.String(length=255), nullable=False),
        sa.Column("authorized_by", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["authorized_by"],
            ["auth_users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["auth_users.user_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "claim_id"),
    )
    op.create_table(
        "auth_revoked_tokens",
        sa.Column("token_id", sa.String(length=64), primary_key=True),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["auth_users.user_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_auth_revoked_tokens_expires_at",
        "auth_revoked_tokens",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_auth_revoked_tokens_expires_at",
        table_name="auth_revoked_tokens",
    )
    op.drop_table("auth_revoked_tokens")
    op.drop_table("claim_user_access")
    op.drop_index("ix_auth_users_active_role", table_name="auth_users")
    op.drop_table("auth_users")
