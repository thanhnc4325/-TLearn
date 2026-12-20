"""Identity separation (migration i7f2d4e6a8b0, owner directive 2026-12-08).

`users` holds LOGIN identities only. Every historical row references the permanent principal (`identity_principals.id`, the same UUID).
When a login identity is archived, its `users` row is removed and an append-only `archived_identities` row keeps the original role and a
pseudonymous display label, so historical attribution can still be shown without exposing the old e-mail. The original e-mail / name are
sealed in `archived_identity_contacts` (no application access; Admin provenance review only through the database function).
Read-only for the application: rows are written by the SECURITY DEFINER archival functions; UPDATE/DELETE are refused by triggers.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ArchivedIdentity(Base):
    __tablename__ = "archived_identities"

    principal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    original_role: Mapped[str] = mapped_column(String(16), nullable=False)
    display_label: Mapped[str] = mapped_column(String(120), nullable=False)
    archived_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    archived_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    archived_via: Mapped[str] = mapped_column(String(16), nullable=False)
    operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, unique=True)


ARCHIVED_LABEL_FALLBACK = "Tài khoản đã lưu trữ"
