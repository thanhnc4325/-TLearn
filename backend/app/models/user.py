from sqlalchemy import Boolean, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPKMixin, pg_enum
from app.models.enums import AccountStatus, UserRole


class User(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        pg_enum(UserRole, "user_role"), nullable=False, default=UserRole.STUDENT
    )
    avatar_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Separate from `is_active` (authentication: can this account log in at
    # all) -- see AccountStatus's own docstring. Column default is ACTIVE
    # (safe for every pre-existing row and for Admin-created accounts);
    # self-registration explicitly overrides this to PENDING_ACTIVATION
    # (see auth_service.register_user's required `account_status` kwarg).
    account_status: Mapped[AccountStatus] = mapped_column(
        pg_enum(AccountStatus, "account_status"), nullable=False, default=AccountStatus.ACTIVE
    )
