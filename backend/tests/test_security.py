import os

from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.main import create_app
from app.persistence import create_test_schema


_SIGNING_SECRET = "claimgraph-signing-key-7f6a3d8e1c4b9a2d"
_ADMIN_PASSWORD = "Local-Admin-Passphrase-90!"


@pytest.fixture(autouse=True)
def clear_claimgraph_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.startswith("CLAIMGRAPH_"):
            monkeypatch.delenv(name)


def _production_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "production",
        "database_url": SecretStr(
            "postgresql+psycopg://user:password@localhost/claimgraph"
        ),
        "auth_token_signing_secret": SecretStr(_SIGNING_SECRET),
        "cors_allowed_origins": ["https://officer.example"],
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_development_defaults_do_not_require_production_auth_secrets() -> None:
    settings = Settings(_env_file=None)

    assert settings.environment == "development"
    assert settings.database_url is None
    assert settings.auth_token_signing_secret is None
    assert settings.cors_allowed_origins == [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


def test_production_requires_postgres_configuration_and_signing_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            auth_token_signing_secret=SecretStr(_SIGNING_SECRET),
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            database_url=SecretStr(
                "postgresql+psycopg://user:password@localhost/claimgraph"
            ),
        )


def test_production_rejects_weak_secret_debug_and_untrusted_cors_defaults() -> None:
    with pytest.raises(ValidationError):
        _production_settings(
            auth_token_signing_secret=SecretStr(
                "change-me-0123456789-abcdefghijk"
            )
        )

    with pytest.raises(ValidationError):
        _production_settings(cors_allowed_origins=["*"])

    with pytest.raises(ValidationError):
        _production_settings(
            cors_allowed_origins=["https://*.officer.example"]
        )

    with pytest.raises(ValidationError):
        _production_settings(cors_allowed_origins=["http://officer.example"])

    with pytest.raises(ValidationError):
        _production_settings(debug=True)

    assert _production_settings().cors_allowed_origins == [
        "https://officer.example"
    ]
    assert _production_settings(test_hook_enabled=True).test_hook_enabled


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
)
def test_local_frontend_login_preflight_allows_auth_headers_and_credentials(
    origin: str,
) -> None:
    app = create_app(
        Settings(
            _env_file=None,
            database_url=None,
            ocr_engine="unavailable",
        )
    )

    with TestClient(app) as client:
        response = client.options(
            "/api/auth/login",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"
    allowed_methods = {
        method.strip()
        for method in response.headers["access-control-allow-methods"].split(",")
    }
    assert {"GET", "POST", "PATCH", "DELETE", "OPTIONS"} <= allowed_methods
    allowed_headers = {
        header.strip().casefold()
        for header in response.headers["access-control-allow-headers"].split(",")
    }
    assert {"authorization", "content-type"} <= allowed_headers


def test_production_requires_credentials_for_configured_soap_endpoint() -> None:
    with pytest.raises(ValidationError):
        _production_settings(
            starr_soap_endpoint="https://soap.example/service"
        )

    with pytest.raises(ValidationError):
        _production_settings(
            starr_soap_endpoint="http://soap.example/service",
            starr_soap_username=SecretStr("username"),
            starr_soap_password=SecretStr("password"),
        )


def test_production_app_rejects_non_postgresql_persistence() -> None:
    settings = _production_settings(database_url="sqlite:///claimgraph.db")

    with pytest.raises(
        RuntimeError,
        match="Unable to configure PostgreSQL persistence",
    ):
        create_app(settings)


def test_production_app_requires_login_and_disables_bootstrap_and_docs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    create_test_schema(engine)
    monkeypatch.setattr("app.main.create_postgres_engine", lambda _: engine)
    app = create_app(_production_settings())
    app.state.identity_service.bootstrap_admin("admin", _ADMIN_PASSWORD)

    with TestClient(app) as client:
        unauthenticated = client.get(
            "/api/eval/claims/unknown",
            headers={"Origin": "https://officer.example"},
        )
        login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": _ADMIN_PASSWORD},
        )
        bootstrap = client.post(
            "/api/auth/bootstrap-admin",
            json={"username": "another", "password": _ADMIN_PASSWORD},
        )
        health = client.get("/health")
        documentation = client.get("/docs")
        authenticated = client.get(
            "/api/eval/claims/unknown",
            headers={
                "Authorization": f"Bearer {login.json()['access_token']}",
                "Origin": "https://officer.example",
            },
        )
        untrusted_origin = client.get(
            "/api/eval/claims/unknown",
            headers={
                "Authorization": f"Bearer {login.json()['access_token']}",
                "Origin": "https://untrusted.example",
            },
        )
        logout = client.post(
            "/api/auth/logout",
            headers={
                "Authorization": f"Bearer {login.json()['access_token']}"
            },
        )
        revoked = client.get(
            "/api/auth/me",
            headers={
                "Authorization": f"Bearer {login.json()['access_token']}"
            },
        )

    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["access-control-allow-origin"] == (
        "https://officer.example"
    )
    assert login.status_code == 200
    assert bootstrap.status_code == 404
    assert health.status_code == 200
    assert documentation.status_code == 404
    assert authenticated.status_code == 404
    assert "access-control-allow-origin" not in untrusted_origin.headers
    assert logout.status_code == 204
    assert revoked.status_code == 401
