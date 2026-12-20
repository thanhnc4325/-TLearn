"""Account protection for Admin account deletion (owner decisions D2 of 2026-12-07, replaced the same day by the DEV account-cleanup policy).

Exactly 4 accounts are protected. `admin@tlearn.edu.vn` is the PRIMARY ADMIN: it can never be deleted, deactivated, restricted or demoted by
anyone, through any API (see also `app.services.admin_service.update_user`).

API-layer copy of the database policy (`public.account_deletion_protections` minus `public.account_deletion_protection_revocations`, migrations
g5d0b2c4e6f8 + h6e1c3d5f7a9; the database function `account_deletion_assess` is the final authority and refuses them independently).
`tests/unit/test_account_protection.py` pins this set to the migrations, so the layers cannot drift apart. The set is code: no API or UI can add
or remove an entry.

Matching mirrors the database: `lower(btrim(email))`, so a protected identity stays protected whatever its role or letter case.
"""

PRIMARY_ADMIN_EMAIL = "admin@tlearn.edu.vn"

PROTECTED_ACCOUNT_EMAILS: frozenset[str] = frozenset({
    PRIMARY_ADMIN_EMAIL,
    "student@tlearn.edu.vn",
    "teacher@tlearn.com",
    "thanh@tlearn.com",
})


def normalize_email(email: str) -> str:
    return email.strip().lower()


def is_primary_admin(email: str | None) -> bool:
    return email is not None and normalize_email(email) == PRIMARY_ADMIN_EMAIL


def is_deletion_protected(email: str | None) -> bool:
    return email is not None and normalize_email(email) in PROTECTED_ACCOUNT_EMAILS
