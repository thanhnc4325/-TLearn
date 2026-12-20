"""Round 17: append-only history of the per-user daily AI request limit chosen by an Admin (table created by migration f4c9a1b3d5e7).
The newest row (highest `seq`) is the effective setting; `daily_limit` NULL = use the environment default (MAX_AI_REQUESTS_PER_DAY_PER_USER).
UPDATE/DELETE are refused by a database trigger; the runtime role is granted SELECT, INSERT only."""
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPKMixin


class AiDailyLimitSetting(UUIDPKMixin, Base):
    __tablename__ = "ai_daily_limit_settings"

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True, nullable=False)
    daily_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    changed_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
