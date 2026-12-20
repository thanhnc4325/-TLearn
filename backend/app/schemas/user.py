import uuid
from datetime import datetime

from pydantic import EmailStr, Field, field_validator

from app.models.enums import AccountStatus, UserRole
from app.schemas.common import CamelModel


class UserOut(CamelModel):
    id: uuid.UUID
    email: EmailStr
    full_name: str
    role: UserRole
    avatar_url: str | None = None
    account_status: AccountStatus
    created_at: datetime


class UserUpdate(CamelModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=255)
    avatar_url: str | None = Field(default=None, max_length=2048)


class ConsentAcceptance(CamelModel):
    """Two independent, unchecked-by-default boxes. Missing/false = not accepted."""

    service_processing: bool = False
    ai_training: bool = False


class ConsentWithdrawRequest(CamelModel):
    consent_type: str
    reason: str | None = Field(default=None, max_length=200)


class RegisterRequest(CamelModel):
    """Public self-registration (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md):
    Student or Teacher may self-register; Admin may not (enforced below,
    not merely by omission) -- Admin accounts can only be created by an
    existing Admin (POST /admin/users). Every self-registered account
    starts PENDING_ACTIVATION regardless of which of these two roles is
    chosen (see auth.py's register() endpoint), not just Student."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=255)
    role: UserRole = UserRole.STUDENT
    consents: ConsentAcceptance | None = None

    @field_validator("role")
    @classmethod
    def _reject_admin_self_registration(cls, v: UserRole) -> UserRole:
        if v == UserRole.ADMIN:
            raise ValueError("Không thể tự đăng ký với vai trò Quản trị viên.")
        return v


class LoginRequest(CamelModel):
    email: EmailStr
    password: str = Field(max_length=128)
    consents: ConsentAcceptance | None = None


class AuthResponse(CamelModel):
    user: UserOut
    token: str


class RefreshRequest(CamelModel):
    refresh_token: str | None = None


class ForgotPasswordRequest(CamelModel):
    email: EmailStr


class ResetPasswordRequest(CamelModel):
    token: str = Field(max_length=2048)
    new_password: str = Field(min_length=8, max_length=128)


class ChangePasswordRequest(CamelModel):
    current_password: str = Field(max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
