from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class UserRole(str, Enum):
    ADMIN = "admin"
    CLAIMS_OFFICER = "claims_officer"


@dataclass(frozen=True)
class Account:
    user_id: str
    username: str
    role: UserRole
    password_hash: str
    is_active: bool
    created_at: datetime
    updated_at: datetime
    token_version: int = 0


@dataclass(frozen=True)
class UserPrincipal:
    user_id: str
    username: str
    role: UserRole
    is_active: bool
    created_at: datetime


@dataclass(frozen=True)
class ClaimAccessAssignment:
    user_id: str
    claim_id: str
    authorized_by: str
    created_at: datetime


@dataclass(frozen=True)
class AuthenticatedSession:
    user: UserPrincipal
    token_id: str
    token_expires_at: datetime


@dataclass(frozen=True)
class IssuedAccessToken:
    access_token: str
    expires_in: int


class AuthenticationError(Exception):
    """Raised when account credentials or an access token are invalid."""


class DuplicateUsernameError(Exception):
    """Raised when an account username is already registered."""


class InitialAdminAlreadyExistsError(Exception):
    """Raised when the initial administrator has already been created."""


class UserNotFoundError(Exception):
    """Raised when a requested account does not exist."""


class AdminAccountUnavailableError(Exception):
    """Raised when password recovery targets a missing or non-active Admin."""


class LastActiveAdminError(Exception):
    """Raised when an update would remove the last active administrator."""


class InvalidAccountError(Exception):
    """Raised when account input does not meet the local account policy."""
