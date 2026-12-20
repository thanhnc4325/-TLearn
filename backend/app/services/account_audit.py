"""Account audit context (final security remediation 2026-12-13, G-06; migration k9h4f6a8c0d2).

The database writes the audit row itself (trigger `account_audit_users_trigger` on `users`), so no code path can change a role, an activation or an
account status without leaving a trace. This module only tells the database WHO acted and in which request, through transaction-local settings:

  tlearn.actor_user_id   the acting user's id (an Admin, or the new user for self-registration)
  tlearn.request_id      a correlation id (the caller's `X-Request-ID` when it is well-formed, else a fresh one)
  tlearn.audit_origin    admin_api | self_registration | password_reset | operator_*
  tlearn.audit_reason    optional free text (<= 500 chars)

`set_config(..., true)` is transaction-local: the values vanish at COMMIT/ROLLBACK, so a pooled connection never carries an actor into the next request.
Before the migration is applied the settings are simply unused (custom `x.y` settings need no declaration): this module is safe to deploy first.
"""

import logging
import re
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_log = logging.getLogger("tlearn.account_audit")
_RID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_REFUSAL_FN = "public.account_audit_record_refusal(uuid,uuid,text,text,text)"


def request_id_from(request) -> str:  # noqa: ANN001 - fastapi.Request or None
    rid = request.headers.get("x-request-id") if request is not None else None
    return rid if rid and _RID.match(rid) else uuid.uuid4().hex


async def set_context(db: AsyncSession, *, actor_id: uuid.UUID | None = None, request_id: str | None = None, origin: str | None = None,
                      reason: str | None = None) -> None:
    """Call inside the transaction that changes `users` (before the COMMIT)."""
    await db.execute(
        text("select set_config('tlearn.actor_user_id', :a, true), set_config('tlearn.request_id', :r, true), "
             "set_config('tlearn.audit_origin', :o, true), set_config('tlearn.audit_reason', :w, true)"),
        {"a": str(actor_id) if actor_id else "", "r": (request_id or "")[:64], "o": (origin or "")[:40], "w": (reason or "")[:500]},
    )


async def record_refusal(db: AsyncSession, *, actor_id: uuid.UUID, target_id: uuid.UUID, action: str, reason_code: str, request_id: str | None) -> bool:
    """Records a REFUSED administrative action in its own transaction (the caller has rolled back its own work). Returns False, and records
    nothing, while the migration is not applied. Never raises for an audit failure: the refusal itself is what the caller reports."""
    try:
        if not await db.scalar(text(f"select to_regprocedure('{_REFUSAL_FN}') is not null")):
            await db.rollback()
            return False
        await db.execute(text("select account_audit_record_refusal(:a, :t, :x, :c, :r)"),
                         {"a": actor_id, "t": target_id, "x": action, "c": reason_code, "r": (request_id or "")[:64]})
        await db.commit()
        return True
    except Exception:  # noqa: BLE001 - the audit write must not mask the refusal the user sees
        await db.rollback()
        _log.error("account audit: could not record a refused %s on %s (reason %s)", action, target_id, reason_code, exc_info=True)
        return False
