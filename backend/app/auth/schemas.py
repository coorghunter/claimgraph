from __future__ import annotations

from datetime import datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    StrictStr,
    model_validator,
)

from app.auth.models import UserRole


class AuthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(AuthRequest):
    username: StrictStr = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=12, max_length=1024)


class BootstrapAdminRequest(LoginRequest):
    pass


class CreateUserRequest(AuthRequest):
    username: StrictStr = Field(min_length=3, max_length=128)
    password: SecretStr = Field(min_length=12, max_length=1024)
    role: UserRole


class UpdateUserRequest(AuthRequest):
    role: UserRole | None = None
    is_active: StrictBool | None = None

    @model_validator(mode="after")
    def require_update_field(self) -> UpdateUserRequest:
        if self.role is None and self.is_active is None:
            raise ValueError("At least one account field must be provided")
        return self


class GrantClaimAccessRequest(AuthRequest):
    claim_id: StrictStr = Field(min_length=1, max_length=255)


class ResetPasswordRequest(AuthRequest):
    password: SecretStr = Field(min_length=12, max_length=1024)


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: str
    username: str
    role: UserRole
    is_active: bool
    created_at: datetime


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class ClaimAccessSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: str
    claim_id: str
    authorized_by: str
    created_at: datetime
