from datetime import datetime, timezone
from threading import RLock
from typing import Protocol

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    delete,
    func,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.auth.models import (
    AdminAccountUnavailableError,
    Account,
    ClaimAccessAssignment,
    DuplicateUsernameError,
    InitialAdminAlreadyExistsError,
    LastActiveAdminError,
    UserNotFoundError,
    UserRole,
)
from app.persistence import PersistenceBase


class IdentityRepository(Protocol):
    def create_user(
        self,
        account: Account,
        only_if_empty: bool = False,
    ) -> Account: ...

    def get_user(self, user_id: str) -> Account | None: ...

    def get_user_by_username(self, username: str) -> Account | None: ...

    def list_users(self) -> tuple[Account, ...]: ...

    def update_user(
        self,
        user_id: str,
        role: UserRole | None,
        is_active: bool | None,
    ) -> Account: ...

    def reset_password(self, user_id: str, password_hash: str) -> None: ...

    def reset_admin_password(
        self,
        username: str,
        password_hash: str,
    ) -> None: ...

    def grant_claim_access(
        self,
        user_id: str,
        claim_id: str,
        authorized_by: str,
    ) -> None: ...

    def revoke_claim_access(self, user_id: str, claim_id: str) -> bool: ...

    def has_claim_access(self, user_id: str, claim_id: str) -> bool: ...

    def list_claim_access(
        self,
        user_id: str,
    ) -> tuple[ClaimAccessAssignment, ...]: ...

    def list_assigned_officers(
        self,
        claim_ids: set[str],
    ) -> tuple[tuple[str, str], ...]: ...

    def revoke_token(
        self,
        token_id: str,
        user_id: str,
        expires_at: datetime,
    ) -> None: ...

    def is_token_revoked(self, token_id: str) -> bool: ...


class IdentityUserRow(PersistenceBase):
    __tablename__ = "auth_users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('admin', 'claims_officer')",
            name="ck_auth_users_role",
        ),
        Index("ix_auth_users_active_role", "is_active", "role"),
    )

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        unique=True,
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    token_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )


class ClaimAccessRow(PersistenceBase):
    __tablename__ = "claim_user_access"

    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("auth_users.user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    claim_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    authorized_by: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("auth_users.user_id"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class RevokedAccessTokenRow(PersistenceBase):
    __tablename__ = "auth_revoked_tokens"
    __table_args__ = (
        Index("ix_auth_revoked_tokens_expires_at", "expires_at"),
    )

    token_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("auth_users.user_id", ondelete="CASCADE"),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    revoked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class InMemoryIdentityRepository:
    def __init__(self) -> None:
        self._users: dict[str, Account] = {}
        self._usernames: dict[str, str] = {}
        self._claim_access: dict[tuple[str, str], ClaimAccessAssignment] = {}
        self._revoked_tokens: dict[str, datetime] = {}
        self._lock = RLock()

    def create_user(
        self,
        account: Account,
        only_if_empty: bool = False,
    ) -> Account:
        with self._lock:
            if only_if_empty and self._users:
                raise InitialAdminAlreadyExistsError
            if account.username in self._usernames:
                raise DuplicateUsernameError
            self._users[account.user_id] = account
            self._usernames[account.username] = account.user_id
            return account

    def get_user(self, user_id: str) -> Account | None:
        with self._lock:
            return self._users.get(user_id)

    def get_user_by_username(self, username: str) -> Account | None:
        with self._lock:
            user_id = self._usernames.get(username)
            return self._users.get(user_id) if user_id is not None else None

    def list_users(self) -> tuple[Account, ...]:
        with self._lock:
            return tuple(
                sorted(self._users.values(), key=lambda account: account.username)
            )

    def update_user(
        self,
        user_id: str,
        role: UserRole | None,
        is_active: bool | None,
    ) -> Account:
        with self._lock:
            current = self._users.get(user_id)
            if current is None:
                raise UserNotFoundError
            updated_role = role if role is not None else current.role
            updated_active = (
                is_active if is_active is not None else current.is_active
            )
            removing_active_admin = (
                current.role is UserRole.ADMIN
                and current.is_active
                and (
                    updated_role is not UserRole.ADMIN
                    or not updated_active
                )
            )
            active_admins = sum(
                account.role is UserRole.ADMIN and account.is_active
                for account in self._users.values()
            )
            if removing_active_admin and active_admins <= 1:
                raise LastActiveAdminError
            updated = Account(
                user_id=current.user_id,
                username=current.username,
                role=updated_role,
                password_hash=current.password_hash,
                is_active=updated_active,
                created_at=current.created_at,
                updated_at=_now(),
                token_version=(
                    current.token_version + 1
                    if current.is_active and not updated_active
                    else current.token_version
                ),
            )
            self._users[user_id] = updated
            return updated

    def reset_password(self, user_id: str, password_hash: str) -> None:
        with self._lock:
            current = self._users.get(user_id)
            if current is None:
                raise UserNotFoundError
            self._users[user_id] = Account(
                user_id=current.user_id,
                username=current.username,
                role=current.role,
                password_hash=password_hash,
                is_active=current.is_active,
                created_at=current.created_at,
                updated_at=_now(),
                token_version=current.token_version + 1,
            )

    def reset_admin_password(
        self,
        username: str,
        password_hash: str,
    ) -> None:
        with self._lock:
            user_id = self._usernames.get(username)
            current = self._users.get(user_id) if user_id is not None else None
            if (
                current is None
                or current.role is not UserRole.ADMIN
                or not current.is_active
            ):
                raise AdminAccountUnavailableError
            self._users[current.user_id] = Account(
                user_id=current.user_id,
                username=current.username,
                role=current.role,
                password_hash=password_hash,
                is_active=current.is_active,
                created_at=current.created_at,
                updated_at=_now(),
                token_version=current.token_version + 1,
            )

    def grant_claim_access(
        self,
        user_id: str,
        claim_id: str,
        authorized_by: str,
    ) -> None:
        with self._lock:
            if user_id not in self._users or authorized_by not in self._users:
                raise UserNotFoundError
            self._claim_access.setdefault(
                (user_id, claim_id),
                ClaimAccessAssignment(
                    user_id=user_id,
                    claim_id=claim_id,
                    authorized_by=authorized_by,
                    created_at=_now(),
                ),
            )

    def revoke_claim_access(self, user_id: str, claim_id: str) -> bool:
        with self._lock:
            pair = (user_id, claim_id)
            if pair not in self._claim_access:
                return False
            del self._claim_access[pair]
            return True

    def has_claim_access(self, user_id: str, claim_id: str) -> bool:
        with self._lock:
            return (user_id, claim_id) in self._claim_access

    def list_claim_access(
        self,
        user_id: str,
    ) -> tuple[ClaimAccessAssignment, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (
                        assignment
                        for assignment in self._claim_access.values()
                        if assignment.user_id == user_id
                    ),
                    key=lambda assignment: assignment.claim_id,
                )
            )

    def list_assigned_officers(
        self,
        claim_ids: set[str],
    ) -> tuple[tuple[str, str], ...]:
        if not claim_ids:
            return ()
        with self._lock:
            return tuple(
                sorted(
                    (
                        (
                            assignment.claim_id,
                            self._users[assignment.user_id].username,
                        )
                        for assignment in self._claim_access.values()
                        if assignment.claim_id in claim_ids
                        and self._users[assignment.user_id].role
                        is UserRole.CLAIMS_OFFICER
                    ),
                    key=lambda item: (item[0], item[1]),
                )
            )

    def revoke_token(
        self,
        token_id: str,
        user_id: str,
        expires_at: datetime,
    ) -> None:
        del user_id
        now = _now()
        with self._lock:
            self._revoked_tokens = {
                existing_id: expiry
                for existing_id, expiry in self._revoked_tokens.items()
                if expiry > now
            }
            self._revoked_tokens[token_id] = expires_at

    def is_token_revoked(self, token_id: str) -> bool:
        with self._lock:
            expires_at = self._revoked_tokens.get(token_id)
            if expires_at is None:
                return False
            if expires_at <= _now():
                del self._revoked_tokens[token_id]
                return False
            return True


class SQLAlchemyIdentityRepository:
    def __init__(self, engine: Engine) -> None:
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    def create_user(
        self,
        account: Account,
        only_if_empty: bool = False,
    ) -> Account:
        try:
            with self._sessions.begin() as session:
                if (
                    only_if_empty
                    and session.get_bind().dialect.name == "postgresql"
                ):
                    session.execute(
                        text("SELECT pg_advisory_xact_lock(:lock_id)"),
                        {"lock_id": 713902641},
                    )
                if only_if_empty and session.scalar(
                    select(func.count()).select_from(IdentityUserRow)
                ):
                    raise InitialAdminAlreadyExistsError
                session.add(
                    IdentityUserRow(
                        user_id=account.user_id,
                        username=account.username,
                        role=account.role.value,
                        password_hash=account.password_hash,
                        is_active=account.is_active,
                        created_at=account.created_at,
                        updated_at=account.updated_at,
                        token_version=account.token_version,
                    )
                )
                session.flush()
            return account
        except IntegrityError:
            raise DuplicateUsernameError from None

    def get_user(self, user_id: str) -> Account | None:
        with self._sessions() as session:
            row = session.get(IdentityUserRow, user_id)
            return _account_from_row(row) if row is not None else None

    def get_user_by_username(self, username: str) -> Account | None:
        with self._sessions() as session:
            row = session.scalar(
                select(IdentityUserRow).where(
                    IdentityUserRow.username == username
                )
            )
            return _account_from_row(row) if row is not None else None

    def list_users(self) -> tuple[Account, ...]:
        with self._sessions() as session:
            rows = session.scalars(
                select(IdentityUserRow).order_by(IdentityUserRow.username)
            )
            return tuple(_account_from_row(row) for row in rows)

    def update_user(
        self,
        user_id: str,
        role: UserRole | None,
        is_active: bool | None,
    ) -> Account:
        with self._sessions.begin() as session:
            active_admins = list(
                session.scalars(
                    select(IdentityUserRow)
                    .where(
                        IdentityUserRow.role == UserRole.ADMIN.value,
                        IdentityUserRow.is_active.is_(True),
                    )
                    .order_by(IdentityUserRow.user_id)
                    .with_for_update()
                )
            )
            row = session.scalar(
                select(IdentityUserRow)
                .where(IdentityUserRow.user_id == user_id)
                .with_for_update()
            )
            if row is None:
                raise UserNotFoundError
            updated_role = role if role is not None else UserRole(row.role)
            updated_active = is_active if is_active is not None else row.is_active
            removing_active_admin = (
                row.role == UserRole.ADMIN.value
                and row.is_active
                and (
                    updated_role is not UserRole.ADMIN
                    or not updated_active
                )
            )
            if removing_active_admin and len(active_admins) <= 1:
                raise LastActiveAdminError
            was_active = row.is_active
            row.role = updated_role.value
            row.is_active = updated_active
            if was_active and not updated_active:
                row.token_version += 1
            row.updated_at = _now()
            session.flush()
            return _account_from_row(row)

    def reset_password(self, user_id: str, password_hash: str) -> None:
        with self._sessions.begin() as session:
            row = session.scalar(
                select(IdentityUserRow)
                .where(IdentityUserRow.user_id == user_id)
                .with_for_update()
            )
            if row is None:
                raise UserNotFoundError
            row.password_hash = password_hash
            row.token_version += 1
            row.updated_at = _now()
            session.flush()

    def reset_admin_password(
        self,
        username: str,
        password_hash: str,
    ) -> None:
        with self._sessions.begin() as session:
            row = session.scalar(
                select(IdentityUserRow)
                .where(IdentityUserRow.username == username)
                .with_for_update()
            )
            if (
                row is None
                or row.role != UserRole.ADMIN.value
                or not row.is_active
            ):
                raise AdminAccountUnavailableError
            row.password_hash = password_hash
            row.token_version += 1
            row.updated_at = _now()
            session.flush()

    def grant_claim_access(
        self,
        user_id: str,
        claim_id: str,
        authorized_by: str,
    ) -> None:
        with self._sessions.begin() as session:
            if session.get(IdentityUserRow, user_id) is None:
                raise UserNotFoundError
            if session.get(IdentityUserRow, authorized_by) is None:
                raise UserNotFoundError
            access = session.get(ClaimAccessRow, (user_id, claim_id))
            if access is None:
                session.add(
                    ClaimAccessRow(
                        user_id=user_id,
                        claim_id=claim_id,
                        authorized_by=authorized_by,
                        created_at=_now(),
                    )
                )

    def revoke_claim_access(self, user_id: str, claim_id: str) -> bool:
        with self._sessions.begin() as session:
            result = session.execute(
                delete(ClaimAccessRow).where(
                    ClaimAccessRow.user_id == user_id,
                    ClaimAccessRow.claim_id == claim_id,
                )
            )
            return result.rowcount > 0

    def has_claim_access(self, user_id: str, claim_id: str) -> bool:
        with self._sessions() as session:
            return (
                session.scalar(
                    select(ClaimAccessRow.user_id).where(
                        ClaimAccessRow.user_id == user_id,
                        ClaimAccessRow.claim_id == claim_id,
                    )
                )
                is not None
            )

    def list_claim_access(
        self,
        user_id: str,
    ) -> tuple[ClaimAccessAssignment, ...]:
        with self._sessions() as session:
            return tuple(
                ClaimAccessAssignment(
                    user_id=row.user_id,
                    claim_id=row.claim_id,
                    authorized_by=row.authorized_by,
                    created_at=_as_utc(row.created_at),
                )
                for row in session.scalars(
                    select(ClaimAccessRow)
                    .where(ClaimAccessRow.user_id == user_id)
                    .order_by(ClaimAccessRow.claim_id)
                )
            )

    def list_assigned_officers(
        self,
        claim_ids: set[str],
    ) -> tuple[tuple[str, str], ...]:
        if not claim_ids:
            return ()
        with self._sessions() as session:
            return tuple(
                session.execute(
                    select(ClaimAccessRow.claim_id, IdentityUserRow.username)
                    .join(
                        IdentityUserRow,
                        IdentityUserRow.user_id == ClaimAccessRow.user_id,
                    )
                    .where(
                        ClaimAccessRow.claim_id.in_(claim_ids),
                        IdentityUserRow.role == UserRole.CLAIMS_OFFICER.value,
                    )
                    .order_by(
                        ClaimAccessRow.claim_id,
                        IdentityUserRow.username,
                    )
                ).all()
            )

    def revoke_token(
        self,
        token_id: str,
        user_id: str,
        expires_at: datetime,
    ) -> None:
        now = _now()
        with self._sessions.begin() as session:
            session.execute(
                delete(RevokedAccessTokenRow).where(
                    RevokedAccessTokenRow.expires_at <= now
                )
            )
            if session.get(RevokedAccessTokenRow, token_id) is None:
                session.add(
                    RevokedAccessTokenRow(
                        token_id=token_id,
                        user_id=user_id,
                        expires_at=expires_at,
                        revoked_at=now,
                    )
                )

    def is_token_revoked(self, token_id: str) -> bool:
        with self._sessions() as session:
            return (
                session.scalar(
                    select(RevokedAccessTokenRow.token_id).where(
                        RevokedAccessTokenRow.token_id == token_id
                    )
                )
                is not None
            )


def _account_from_row(row: IdentityUserRow) -> Account:
    return Account(
        user_id=row.user_id,
        username=row.username,
        role=UserRole(row.role),
        password_hash=row.password_hash,
        is_active=row.is_active,
        created_at=_as_utc(row.created_at),
        updated_at=_as_utc(row.updated_at),
        token_version=row.token_version,
    )


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)
