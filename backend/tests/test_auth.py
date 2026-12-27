import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app.auth.models import (
    AuthenticationError,
    InitialAdminAlreadyExistsError,
    LastActiveAdminError,
    UserRole,
)
from app.auth.repository import (
    InMemoryIdentityRepository,
    SQLAlchemyIdentityRepository,
)
from app.auth.service import IdentityService
from app.persistence import create_test_schema


_SIGNING_SECRET = "claimgraph-auth-test-key-7f6a3d8e1c4b9a2d"
_PASSWORD = "Officer-Password-For-Test-23!"


def test_argon2id_password_hash_login_and_token_revocation() -> None:
    repository = InMemoryIdentityRepository()
    identity = IdentityService(
        repository,
        _SIGNING_SECRET,
        access_token_lifetime_seconds=600,
    )
    admin = identity.bootstrap_admin("Admin.User", _PASSWORD)
    account = identity.create_user(
        "Officer.One",
        _PASSWORD,
        UserRole.CLAIMS_OFFICER,
    )

    stored_account = repository.get_user(account.user_id)
    token = identity.login("OFFICER.ONE", _PASSWORD)
    authenticated = identity.authenticate_access_token(token.access_token)

    assert stored_account is not None
    assert stored_account.password_hash.startswith("$argon2id$")
    assert _PASSWORD not in stored_account.password_hash
    assert token.expires_in == 600
    assert authenticated.user.username == "officer.one"
    assert authenticated.user.role is UserRole.CLAIMS_OFFICER
    assert admin.role is UserRole.ADMIN
    with pytest.raises(AuthenticationError):
        identity.authenticate_access_token(f"{token.access_token}x")

    identity.revoke_session(authenticated)
    with pytest.raises(AuthenticationError):
        identity.authenticate_access_token(token.access_token)


def test_deactivation_revokes_existing_tokens_even_after_reactivation() -> None:
    identity = IdentityService(
        InMemoryIdentityRepository(),
        _SIGNING_SECRET,
    )
    officer = identity.create_user(
        "officer",
        _PASSWORD,
        UserRole.CLAIMS_OFFICER,
    )
    token = identity.login("officer", _PASSWORD)

    identity.update_user(officer.user_id, None, False)
    identity.update_user(officer.user_id, None, True)

    with pytest.raises(AuthenticationError):
        identity.authenticate_access_token(token.access_token)


def test_access_token_expiry_is_enforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = IdentityService(
        InMemoryIdentityRepository(),
        _SIGNING_SECRET,
        access_token_lifetime_seconds=60,
    )
    identity.create_user("officer", _PASSWORD, UserRole.CLAIMS_OFFICER)
    issued = identity.login("officer", _PASSWORD)
    now = time.time()
    monkeypatch.setattr("app.auth.service.time.time", lambda: now + 60)

    with pytest.raises(AuthenticationError):
        identity.authenticate_access_token(issued.access_token)


def test_bootstrap_is_one_time_and_last_active_admin_is_preserved() -> None:
    identity = IdentityService(
        InMemoryIdentityRepository(),
        _SIGNING_SECRET,
    )
    admin = identity.bootstrap_admin("admin", _PASSWORD)
    with pytest.raises(InitialAdminAlreadyExistsError):
        identity.bootstrap_admin("second-admin", _PASSWORD)
    with pytest.raises(LastActiveAdminError):
        identity.update_user(admin.user_id, None, False)


def test_database_accounts_assignments_and_revocations_survive_restart(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "identity.sqlite"
    engine = create_engine(f"sqlite:///{database_path}")
    create_test_schema(engine)
    first_service = IdentityService(
        SQLAlchemyIdentityRepository(engine),
        _SIGNING_SECRET,
    )
    admin = first_service.bootstrap_admin("admin", _PASSWORD)
    officer = first_service.create_user(
        "officer",
        _PASSWORD,
        UserRole.CLAIMS_OFFICER,
    )
    first_service.grant_claim_access(
        officer.user_id,
        "CLM001",
        admin.user_id,
    )
    assert first_service.list_assigned_officers({"CLM001"}) == (
        ("CLM001", "officer"),
    )
    issued = first_service.login("officer", _PASSWORD)
    session = first_service.authenticate_access_token(issued.access_token)
    first_service.revoke_session(session)
    engine.dispose()

    restarted_engine = create_engine(f"sqlite:///{database_path}")
    restarted_service = IdentityService(
        SQLAlchemyIdentityRepository(restarted_engine),
        _SIGNING_SECRET,
    )
    restored_officer = restarted_service.get_user(officer.user_id)
    restored_access = restarted_service.list_claim_access(officer.user_id)
    new_token = restarted_service.login("officer", _PASSWORD)

    assert restored_officer is not None
    assert restored_officer.role is UserRole.CLAIMS_OFFICER
    assert restored_access[0].claim_id == "CLM001"
    assert restored_access[0].authorized_by == admin.user_id
    assert restarted_service.has_claim_access(officer.user_id, "CLM001")
    with pytest.raises(AuthenticationError):
        restarted_service.authenticate_access_token(issued.access_token)
    assert (
        restarted_service.authenticate_access_token(new_token.access_token)
        .user.user_id
        == officer.user_id
    )
    restarted_engine.dispose()
