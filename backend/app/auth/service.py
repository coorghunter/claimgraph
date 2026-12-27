import base64
import binascii
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone
from uuid import uuid4

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.auth.models import (
    Account,
    AuthenticatedSession,
    AuthenticationError,
    ClaimAccessAssignment,
    InitialAdminAlreadyExistsError,
    InvalidAccountError,
    IssuedAccessToken,
    UserNotFoundError,
    UserPrincipal,
    UserRole,
)
from app.auth.repository import IdentityRepository


_PASSWORD_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65_536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash(
    "claimgraph-dummy-password-verification"
)
_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9._@+-]{3,128}$")
_TOKEN_PART_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
_TOKEN_ISSUER = "claimgraph"
_TOKEN_AUDIENCE = "claimgraph-api"


class IdentityService:
    def __init__(
        self,
        repository: IdentityRepository,
        signing_secret: str,
        access_token_lifetime_seconds: int = 900,
    ) -> None:
        if len(signing_secret) < 32:
            raise ValueError("Token signing secret must contain at least 32 characters")
        if not 0 < access_token_lifetime_seconds <= 3600:
            raise ValueError("Access tokens must expire within one hour")
        self._repository = repository
        self._signing_key = signing_secret.encode("utf-8")
        self._token_lifetime = access_token_lifetime_seconds

    def bootstrap_admin(self, username: str, password: str) -> UserPrincipal:
        if self._repository.list_users():
            raise InitialAdminAlreadyExistsError
        account = self._new_account(username, password, UserRole.ADMIN)
        created = self._repository.create_user(account, only_if_empty=True)
        return _principal(created)

    def create_user(
        self,
        username: str,
        password: str,
        role: UserRole,
    ) -> UserPrincipal:
        account = self._new_account(username, password, role)
        created = self._repository.create_user(account)
        return _principal(created)

    def list_users(self) -> tuple[UserPrincipal, ...]:
        return tuple(_principal(account) for account in self._repository.list_users())

    def get_user(self, user_id: str) -> UserPrincipal | None:
        account = self._repository.get_user(user_id)
        return _principal(account) if account is not None else None

    def update_user(
        self,
        user_id: str,
        role: UserRole | None,
        is_active: bool | None,
    ) -> UserPrincipal:
        return _principal(
            self._repository.update_user(user_id, role, is_active)
        )

    def reset_password(self, user_id: str, password: str) -> None:
        _validate_password(password)
        self._repository.reset_password(
            user_id,
            _PASSWORD_HASHER.hash(password),
        )

    def reset_admin_password(self, username: str, password: str) -> None:
        normalized_username = _normalize_username(username)
        _validate_password(password)
        self._repository.reset_admin_password(
            normalized_username,
            _PASSWORD_HASHER.hash(password),
        )

    def login(self, username: str, password: str) -> IssuedAccessToken:
        try:
            normalized_username = _normalize_username(username)
        except InvalidAccountError:
            self._verify_dummy_hash(password)
            raise AuthenticationError from None
        account = self._repository.get_user_by_username(normalized_username)
        encoded_hash = (
            account.password_hash if account is not None else _DUMMY_PASSWORD_HASH
        )
        try:
            _PASSWORD_HASHER.verify(encoded_hash, password)
        except (InvalidHashError, VerificationError, VerifyMismatchError):
            raise AuthenticationError from None
        if account is None or not account.is_active:
            raise AuthenticationError
        return self._issue_token(account)

    def authenticate_access_token(self, token: str) -> AuthenticatedSession:
        payload = self._decode_token(token)
        user_id = payload["sub"]
        account = self._repository.get_user(user_id)
        if (
            account is None
            or not account.is_active
            or payload["ver"] != account.token_version
            or self._repository.is_token_revoked(payload["jti"])
        ):
            raise AuthenticationError
        return AuthenticatedSession(
            user=_principal(account),
            token_id=payload["jti"],
            token_expires_at=datetime.fromtimestamp(
                payload["exp"],
                tz=timezone.utc,
            ),
        )

    def revoke_session(self, session: AuthenticatedSession) -> None:
        self._repository.revoke_token(
            session.token_id,
            session.user.user_id,
            session.token_expires_at,
        )

    def grant_claim_access(
        self,
        user_id: str,
        claim_id: str,
        authorized_by: str,
    ) -> None:
        normalized_claim_id = _normalize_claim_id(claim_id)
        if self._repository.get_user(user_id) is None:
            raise UserNotFoundError
        self._repository.grant_claim_access(
            user_id,
            normalized_claim_id,
            authorized_by,
        )

    def revoke_claim_access(self, user_id: str, claim_id: str) -> bool:
        return self._repository.revoke_claim_access(
            user_id,
            _normalize_claim_id(claim_id),
        )

    def has_claim_access(self, user_id: str, claim_id: str) -> bool:
        return self._repository.has_claim_access(
            user_id,
            _normalize_claim_id(claim_id),
        )

    def list_claim_access(
        self,
        user_id: str,
    ) -> tuple[ClaimAccessAssignment, ...]:
        return self._repository.list_claim_access(user_id)

    def list_assigned_officers(
        self,
        claim_ids: set[str],
    ) -> tuple[tuple[str, str], ...]:
        return self._repository.list_assigned_officers(claim_ids)

    def _new_account(
        self,
        username: str,
        password: str,
        role: UserRole,
    ) -> Account:
        normalized_username = _normalize_username(username)
        _validate_password(password)
        now = datetime.now(timezone.utc)
        return Account(
            user_id=str(uuid4()),
            username=normalized_username,
            role=role,
            password_hash=_PASSWORD_HASHER.hash(password),
            is_active=True,
            created_at=now,
            updated_at=now,
        )

    def _issue_token(self, account: Account) -> IssuedAccessToken:
        issued_at = int(time.time())
        payload = {
            "aud": _TOKEN_AUDIENCE,
            "exp": issued_at + self._token_lifetime,
            "iat": issued_at,
            "iss": _TOKEN_ISSUER,
            "jti": uuid4().hex,
            "sub": account.user_id,
            "ver": account.token_version,
        }
        header = {"alg": "HS256", "typ": "JWT"}
        unsigned = f"{_encode_segment(header)}.{_encode_segment(payload)}"
        signature = hmac.new(
            self._signing_key,
            unsigned.encode("ascii"),
            hashlib.sha256,
        ).digest()
        token = f"{unsigned}.{_encode_bytes(signature)}"
        return IssuedAccessToken(
            access_token=token,
            expires_in=self._token_lifetime,
        )

    def _decode_token(self, token: str) -> dict[str, int | str]:
        try:
            if len(token) > 8192:
                raise ValueError
            header_part, payload_part, signature_part = token.split(".")
            if not all(
                _TOKEN_PART_PATTERN.fullmatch(part)
                for part in (header_part, payload_part, signature_part)
            ):
                raise ValueError
            header = _decode_segment(header_part)
            if header != {"alg": "HS256", "typ": "JWT"}:
                raise ValueError
            unsigned = f"{header_part}.{payload_part}"
            expected_signature = hmac.new(
                self._signing_key,
                unsigned.encode("ascii"),
                hashlib.sha256,
            ).digest()
            supplied_signature = _decode_bytes(signature_part)
            if not hmac.compare_digest(
                expected_signature,
                supplied_signature,
            ):
                raise ValueError
            payload = _decode_segment(payload_part)
            if not isinstance(payload, dict):
                raise ValueError
            subject = payload.get("sub")
            token_id = payload.get("jti")
            issued_at = payload.get("iat")
            expires_at = payload.get("exp")
            token_version = payload.get("ver")
            now = int(time.time())
            if (
                payload.get("iss") != _TOKEN_ISSUER
                or payload.get("aud") != _TOKEN_AUDIENCE
                or not isinstance(subject, str)
                or not subject
                or not isinstance(token_id, str)
                or not token_id
                or type(issued_at) is not int
                or type(expires_at) is not int
                or type(token_version) is not int
                or token_version < 0
                or issued_at > now + 30
                or expires_at <= now
                or expires_at <= issued_at
                or expires_at - issued_at > self._token_lifetime
            ):
                raise ValueError
            return payload
        except (
            ValueError,
            binascii.Error,
            TypeError,
            KeyError,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ):
            raise AuthenticationError from None

    @staticmethod
    def _verify_dummy_hash(password: str) -> None:
        try:
            _PASSWORD_HASHER.verify(_DUMMY_PASSWORD_HASH, password)
        except (InvalidHashError, VerificationError, VerifyMismatchError):
            pass


def _normalize_username(username: str) -> str:
    if not isinstance(username, str):
        raise InvalidAccountError
    normalized = username.strip().casefold()
    if not _USERNAME_PATTERN.fullmatch(normalized):
        raise InvalidAccountError
    return normalized


def _normalize_claim_id(claim_id: str) -> str:
    if not isinstance(claim_id, str):
        raise InvalidAccountError
    normalized = claim_id.strip()
    if not normalized or len(normalized) > 255:
        raise InvalidAccountError
    return normalized


def _validate_password(password: str) -> None:
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise InvalidAccountError


def _principal(account: Account) -> UserPrincipal:
    return UserPrincipal(
        user_id=account.user_id,
        username=account.username,
        role=account.role,
        is_active=account.is_active,
        created_at=account.created_at,
    )


def _encode_segment(value: dict[str, object]) -> str:
    raw = json.dumps(value, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )
    return _encode_bytes(raw)


def _encode_bytes(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode_segment(value: str) -> object:
    return json.loads(_decode_bytes(value))


def _decode_bytes(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)
