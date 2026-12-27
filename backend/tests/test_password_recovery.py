from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from app.auth.models import (
    AdminAccountUnavailableError,
    AuthenticationError,
    UserRole,
)
from app.auth.repository import (
    InMemoryIdentityRepository,
    SQLAlchemyIdentityRepository,
)
from app.auth.service import IdentityService
from app.persistence import create_test_schema
from scripts import recover_admin_password


_SIGNING_SECRET = "claimgraph-auth-test-key-7f6a3d8e1c4b9a2d"
_OLD_PASSWORD = "Officer-Password-For-Test-23!"
_NEW_PASSWORD = "Admin-Recovery-Password-24!"


def test_recovery_cli_resets_admin_password_and_invalidates_sessions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'identity.sqlite'}")
    create_test_schema(engine)
    identity = IdentityService(
        SQLAlchemyIdentityRepository(engine),
        _SIGNING_SECRET,
    )
    admin = identity.bootstrap_admin("test-admin", _OLD_PASSWORD)
    prior_token = identity.login("test-admin", _OLD_PASSWORD).access_token
    settings = SimpleNamespace(
        environment="development",
        database_url=SecretStr("postgresql+psycopg://local/test"),
        auth_token_signing_secret=SecretStr(_SIGNING_SECRET),
        auth_access_token_lifetime_seconds=900,
    )
    username_prompts: list[str] = []
    password_prompts: list[str] = []

    def use_test_engine(database_url: str) -> Engine:
        assert database_url == "postgresql+psycopg://local/test"
        return engine

    monkeypatch.setattr(recover_admin_password, "Settings", lambda: settings)
    monkeypatch.setattr(
        recover_admin_password,
        "create_postgres_engine",
        use_test_engine,
    )
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt: username_prompts.append(prompt) or "test-admin",
    )
    monkeypatch.setattr(
        recover_admin_password.getpass,
        "getpass",
        lambda prompt: password_prompts.append(prompt) or _NEW_PASSWORD,
    )

    recover_admin_password.main()

    output = capsys.readouterr().out
    assert "password reset" in output
    assert _NEW_PASSWORD not in output
    assert _OLD_PASSWORD not in output
    assert username_prompts == ["Admin username: "]
    assert password_prompts == ["New password: ", "Confirm new password: "]
    with pytest.raises(AuthenticationError):
        identity.authenticate_access_token(prior_token)
    assert identity.login("test-admin", _NEW_PASSWORD).access_token
    users = identity.list_users()
    assert len(users) == 1
    assert users[0].user_id == admin.user_id
    assert users[0].role is UserRole.ADMIN
    engine.dispose()


def test_admin_recovery_rejects_missing_inactive_and_non_admin_accounts() -> None:
    identity = IdentityService(
        InMemoryIdentityRepository(),
        _SIGNING_SECRET,
    )
    identity.bootstrap_admin("primary-admin", _OLD_PASSWORD)
    inactive_admin = identity.create_user(
        "inactive-admin",
        _OLD_PASSWORD,
        UserRole.ADMIN,
    )
    officer = identity.create_user(
        "claims-officer",
        _OLD_PASSWORD,
        UserRole.CLAIMS_OFFICER,
    )
    identity.update_user(inactive_admin.user_id, None, False)

    for username in ("missing-admin", "claims-officer", "inactive-admin"):
        with pytest.raises(AdminAccountUnavailableError):
            identity.reset_admin_password(username, _NEW_PASSWORD)

    assert identity.login("claims-officer", _OLD_PASSWORD).access_token
    officer_after = identity.get_user(officer.user_id)
    inactive_admin_after = identity.get_user(inactive_admin.user_id)
    assert officer_after is not None
    assert officer_after.role is UserRole.CLAIMS_OFFICER
    assert inactive_admin_after is not None
    assert inactive_admin_after.is_active is False


def test_recovery_cli_refuses_production_before_prompt_or_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        recover_admin_password,
        "Settings",
        lambda: SimpleNamespace(environment="production"),
    )

    def unexpected_call(*_args: object, **_kwargs: object) -> None:
        raise AssertionError(
            "Production recovery must stop before prompting or DB access "
            f"(args={len(_args)}, kwargs={len(_kwargs)})"
        )

    monkeypatch.setattr("builtins.input", unexpected_call)
    monkeypatch.setattr(
        recover_admin_password.getpass,
        "getpass",
        unexpected_call,
    )
    monkeypatch.setattr(
        recover_admin_password,
        "create_postgres_engine",
        unexpected_call,
    )

    with pytest.raises(SystemExit, match="disabled in production"):
        recover_admin_password.main()


def test_recovery_cli_refuses_mismatched_passwords_before_database_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        environment="development",
        database_url=SecretStr("postgresql+psycopg://local/test"),
    )
    prompts = iter(("new-admin-password-24!", "different-password-24!"))
    monkeypatch.setattr(recover_admin_password, "Settings", lambda: settings)

    def read_username(prompt: str) -> str:
        assert prompt == "Admin username: "
        return "test-admin"

    def read_password(prompt: str) -> str:
        assert prompt in {"New password: ", "Confirm new password: "}
        return next(prompts)

    monkeypatch.setattr("builtins.input", read_username)
    monkeypatch.setattr(
        recover_admin_password.getpass,
        "getpass",
        read_password,
    )

    def unexpected_database_access(*args: object, **kwargs: object) -> None:
        raise AssertionError(
            "Mismatched passwords must not access the database "
            f"(args={len(args)}, kwargs={len(kwargs)})"
        )

    monkeypatch.setattr(
        recover_admin_password,
        "create_postgres_engine",
        unexpected_database_access,
    )

    with pytest.raises(SystemExit, match="Passwords do not match"):
        recover_admin_password.main()
