"""Display of historical attribution after login identities are archived (migration i7f2d4e6a8b0).

A historical row (course, submission, support request, ...) keeps the UUID of its principal. While the account can log in, `users` resolves it;
once archived, only `archived_identities` does (pseudonymous label + original role, never the old e-mail). Helpers here give one consistent
answer for both, so views neither crash on a missing login row nor silently drop historical rows (no INNER JOIN against `users`).
"""
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import ARCHIVED_LABEL_FALLBACK, ArchivedIdentity
from app.models.user import User


async def principal_name(db: AsyncSession, principal_id: uuid.UUID | None, user: User | None = None) -> str:
    """Full name of a login identity, or the archive label of an archived one."""
    if user is not None:
        return user.full_name
    if principal_id is None:
        return ARCHIVED_LABEL_FALLBACK
    archived = await db.get(ArchivedIdentity, principal_id)
    return archived.display_label if archived is not None else ARCHIVED_LABEL_FALLBACK


def label_or_fallback(archived: ArchivedIdentity | None) -> str:
    return archived.display_label if archived is not None else ARCHIVED_LABEL_FALLBACK
