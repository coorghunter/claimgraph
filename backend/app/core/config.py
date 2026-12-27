from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal

from pydantic import (
    AnyHttpUrl,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


_LOCAL_CORS_ORIGINS = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)


class Settings(BaseSettings):
    app_name: str = "ClaimGraph"
    environment: Literal["development", "test", "production"] = "development"
    debug: bool = False
    test_hook_enabled: bool = False
    ocr_engine: Literal["unavailable", "paddleocr", "tesseract"] = "tesseract"
    ocr_language: str = "en"
    tesseract_language: str = "eng"
    starr_soap_base_url: AnyHttpUrl | None = None
    starr_soap_endpoint_path: str = "/core"
    starr_soap_endpoint: AnyHttpUrl | None = None
    starr_soap_timeout_seconds: float = Field(default=5.0, gt=0)
    starr_soap_username: SecretStr | None = None
    starr_soap_password: SecretStr | None = None
    starr_soap_actions: dict[str, str] = Field(default_factory=dict)
    starr_soap_response_wrappers: dict[str, str] = Field(
        default_factory=lambda: {
            "Login": "LoginResponse",
            "GetPolicy": "GetPolicyResponse",
            "SubmitClaimDecision": "SubmitClaimDecisionResponse",
            "GetClaimStatus": "GetClaimStatusResponse",
        }
    )
    starr_soap_retry_attempts: int = Field(default=5, ge=1, le=10)
    starr_soap_retry_base_delay_seconds: float = Field(
        default=0.1,
        ge=0,
        le=5,
    )
    starr_soap_retry_max_delay_seconds: float = Field(
        default=2.0,
        gt=0,
        le=30,
    )
    starr_soap_session_max_age_seconds: float = Field(
        default=300.0,
        gt=0,
        le=300,
    )
    starr_soap_session_max_calls: int = Field(
        default=25,
        ge=1,
        le=25,
    )
    policy_reasoning_provider: Literal[
        "disabled",
        "openai_compatible",
    ] = "disabled"
    policy_reasoning_model: str | None = None
    policy_reasoning_endpoint: AnyHttpUrl | None = None
    policy_reasoning_api_key: SecretStr | None = None
    policy_reasoning_timeout_seconds: float = Field(
        default=20.0,
        gt=0,
        le=120,
    )
    auth_token_signing_secret: SecretStr | None = None
    auth_access_token_lifetime_seconds: int = Field(
        default=900,
        gt=0,
        le=3600,
    )
    cors_allowed_origins: list[str] = Field(default_factory=list)
    database_url: SecretStr | None = None
    job_lease_seconds: float = Field(default=60.0, gt=0)
    job_recovery_poll_seconds: float = Field(default=1.0, gt=0)
    job_shutdown_grace_seconds: float = Field(default=30.0, ge=0)
    document_processing_max_attempts: int = Field(default=3, ge=1, le=5)
    max_document_size_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    max_document_pages: int = Field(default=500, gt=0)
    max_image_pixels: int = Field(default=40_000_000, gt=0)
    document_upload_root: Path | None = None
    allowed_document_extensions: list[str] = Field(
        default_factory=lambda: [".pdf", ".jpg", ".jpeg"]
    )

    @field_validator("auth_token_signing_secret")
    @classmethod
    def validate_auth_token_signing_secret(
        cls,
        value: SecretStr | None,
    ) -> SecretStr | None:
        if value is None:
            return None
        token = value.get_secret_value()
        insecure_defaults = {
            "changeme",
            "change-me",
            "default",
            "password",
            "secret",
            "test",
        }
        normalized_token = token.casefold()
        if (
            len(token) < 32
            or token != token.strip()
            or len(set(token)) < 12
            or normalized_token in insecure_defaults
            or normalized_token.startswith(
                ("changeme", "change-me", "replace-me", "your-", "example")
            )
        ):
            raise ValueError(
                "Authentication signing secret must be strong and non-default"
            )
        return value

    @field_validator("cors_allowed_origins")
    @classmethod
    def validate_cors_origins(cls, origins: list[str]) -> list[str]:
        normalized: list[str] = []
        for origin in origins:
            value = origin.rstrip("/")
            parsed = urlsplit(value)
            if (
                value == "*"
                or parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or "*" in parsed.netloc
                or parsed.hostname is None
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("CORS origins must be explicit HTTP(S) origins")
            try:
                parsed.port
            except ValueError as exc:
                raise ValueError("CORS origin contains an invalid port") from exc
            normalized.append(value)
        if len(normalized) != len(set(normalized)):
            raise ValueError("CORS origins must not contain duplicates")
        return normalized

    @field_validator("allowed_document_extensions")
    @classmethod
    def validate_document_extensions(
        cls,
        extensions: list[str],
    ) -> list[str]:
        supported = {".pdf", ".jpg", ".jpeg"}
        normalized = [extension.casefold() for extension in extensions]
        if not normalized or any(extension not in supported for extension in normalized):
            raise ValueError(
                "Allowed document extensions must be selected from .pdf, .jpg, .jpeg"
            )
        if len(normalized) != len(set(normalized)):
            raise ValueError("Allowed document extensions must be unique")
        return normalized

    @field_validator("starr_soap_endpoint_path")
    @classmethod
    def validate_starr_soap_endpoint_path(cls, path: str) -> str:
        parsed = urlsplit(path)
        if (
            not path.startswith("/")
            or parsed.scheme
            or parsed.netloc
            or parsed.query
            or parsed.fragment
            or any(part == ".." for part in parsed.path.split("/"))
        ):
            raise ValueError("Starr SOAP endpoint path must be an absolute path")
        return path

    @field_validator("starr_soap_actions")
    @classmethod
    def validate_starr_soap_actions(
        cls,
        actions: dict[str, str],
    ) -> dict[str, str]:
        supported = {
            "Login",
            "GetPolicy",
            "SubmitClaimDecision",
            "GetClaimStatus",
        }
        if any(operation not in supported for operation in actions):
            raise ValueError("Starr SOAP actions contain an invalid mapping")
        return {operation: action.strip() for operation, action in actions.items()}

    @field_validator("starr_soap_response_wrappers")
    @classmethod
    def validate_starr_soap_response_wrappers(
        cls,
        wrappers: dict[str, str],
    ) -> dict[str, str]:
        supported = {
            "Login",
            "GetPolicy",
            "SubmitClaimDecision",
            "GetClaimStatus",
        }
        if any(
            operation not in supported or not wrapper.strip()
            for operation, wrapper in wrappers.items()
        ):
            raise ValueError(
                "Starr SOAP response wrappers contain an invalid mapping"
            )
        return {
            operation: wrapper.strip()
            for operation, wrapper in wrappers.items()
        }

    @property
    def effective_starr_soap_base_url(self) -> AnyHttpUrl | None:
        return self.starr_soap_base_url or self.starr_soap_endpoint

    @model_validator(mode="after")
    def validate_starr_soap_configuration(self) -> Settings:
        if (
            self.starr_soap_base_url is not None
            and self.starr_soap_endpoint is not None
            and str(self.starr_soap_base_url)
            != str(self.starr_soap_endpoint)
        ):
            raise ValueError(
                "Only one Starr SOAP base URL setting may be configured"
            )
        base_url = self.effective_starr_soap_base_url
        if base_url is not None:
            if base_url.username is not None or base_url.password is not None:
                raise ValueError(
                    "Starr SOAP URL must not contain embedded credentials"
                )
            parsed_base_url = urlsplit(str(base_url))
            if parsed_base_url.query or parsed_base_url.fragment:
                raise ValueError(
                    "Starr SOAP base URL must not contain a query or fragment"
                )
            required_actions = {
                "Login",
                "GetPolicy",
                "SubmitClaimDecision",
                "GetClaimStatus",
            }
            if not required_actions <= self.starr_soap_actions.keys():
                raise ValueError(
                    "All Starr SOAPAction mappings are required when SOAP is configured"
                )
            if not required_actions <= self.starr_soap_response_wrappers.keys():
                raise ValueError(
                    "All Starr SOAP response wrapper mappings are required"
                )
            if (
                self.starr_soap_username is None
                or self.starr_soap_password is None
                or not self.starr_soap_username.get_secret_value().strip()
                or not self.starr_soap_password.get_secret_value().strip()
            ):
                raise ValueError(
                    "Configured Starr SOAP endpoint requires credentials"
                )
        elif (
            self.starr_soap_username is not None
            or self.starr_soap_password is not None
        ):
            raise ValueError(
                "Starr SOAP credentials require a configured endpoint"
            )
        if (
            self.starr_soap_retry_max_delay_seconds
            < self.starr_soap_retry_base_delay_seconds
        ):
            raise ValueError(
                "Starr SOAP retry maximum must be at least its base delay"
            )
        return self

    @field_validator("policy_reasoning_model")
    @classmethod
    def validate_policy_reasoning_model(
        cls,
        model: str | None,
    ) -> str | None:
        if model is None:
            return None
        normalized = model.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_policy_reasoning_configuration(self) -> Settings:
        if self.policy_reasoning_provider == "disabled":
            return self
        if (
            self.policy_reasoning_model is None
            or self.policy_reasoning_endpoint is None
            or self.policy_reasoning_api_key is None
            or not self.policy_reasoning_api_key.get_secret_value().strip()
        ):
            raise ValueError(
                "Enabled policy reasoning requires model, endpoint, and API key"
            )
        endpoint = self.policy_reasoning_endpoint
        parsed_endpoint = urlsplit(str(endpoint))
        if (
            endpoint.username is not None
            or endpoint.password is not None
            or parsed_endpoint.query
            or parsed_endpoint.fragment
        ):
            raise ValueError(
                "Policy reasoning endpoint must not contain credentials, "
                "query parameters, or a fragment"
            )
        if self.environment == "production" and endpoint.scheme != "https":
            raise ValueError(
                "Production policy reasoning endpoint must use HTTPS"
            )
        return self

    @model_validator(mode="after")
    def add_local_development_cors_origins(self) -> Settings:
        if self.environment != "production":
            self.cors_allowed_origins = list(
                dict.fromkeys(
                    (*self.cors_allowed_origins, *_LOCAL_CORS_ORIGINS)
                )
            )
        return self

    @model_validator(mode="after")
    def validate_production_configuration(self) -> Settings:
        if self.environment == "production":
            if (
                self.database_url is None
                or not self.database_url.get_secret_value().strip()
            ):
                raise ValueError(
                    "CLAIMGRAPH_DATABASE_URL is required in production"
                )
            if self.debug:
                raise ValueError("Debug mode must be disabled in production")
            if self.auth_token_signing_secret is None:
                raise ValueError(
                    "CLAIMGRAPH_AUTH_TOKEN_SIGNING_SECRET is required in production"
                )
            if any(
                not origin.startswith("https://")
                for origin in self.cors_allowed_origins
            ):
                raise ValueError(
                    "Production CORS origins must use HTTPS"
                )
            soap_base_url = self.effective_starr_soap_base_url
            if soap_base_url is not None:
                if (
                    self.starr_soap_username is None
                    or self.starr_soap_password is None
                    or not self.starr_soap_username.get_secret_value().strip()
                    or not self.starr_soap_password.get_secret_value().strip()
                ):
                    raise ValueError(
                        "Configured production SOAP endpoint requires credentials"
                    )
                if soap_base_url.scheme != "https":
                    raise ValueError(
                        "Production Starr SOAP endpoint must use HTTPS"
                    )
        return self

    model_config = SettingsConfigDict(
        env_prefix="CLAIMGRAPH_",
        env_file=".env",
        extra="ignore",
    )
