"""Consent & labeling workflow (2026-12-14): ONE vocabulary for the two independent participation decisions.

  * Student  -> "Chương trình cải thiện AI TLearn" (standing participation, `training_participation`, policy = approved STUDENT policy version + SHA-256)
  * Teacher  -> "Chương trình gán nhãn dữ liệu AI" (Teacher participation, `user_consents` type `teacher_labeling`, document version + SHA-256 in code)

The two are NEVER mixed: a Teacher's participation is not a Student's consent and grants nothing about any recording; a Student's participation
does not let anybody review anything without the Teacher's own participation.

States (identical names for both audiences):
  NOT_DECIDED         no decision recorded yet
  GRANTED             the latest decision is a grant under the CURRENT text (version + hash)
  DECLINED            the latest decision is "Tôi không tham gia lúc này"
  WITHDRAWN           the latest decision is a withdrawal of an earlier grant
  RECONSENT_REQUIRED  the latest decision is a grant, but under a text that is no longer the current one (a new version was approved)

These functions are PURE (no database access) so the mapping is unit-tested exactly; the services feed them the latest append-only row.
"""
from __future__ import annotations

NOT_DECIDED = "NOT_DECIDED"
GRANTED = "GRANTED"
DECLINED = "DECLINED"
WITHDRAWN = "WITHDRAWN"
RECONSENT_REQUIRED = "RECONSENT_REQUIRED"
STATES = (NOT_DECIDED, GRANTED, DECLINED, WITHDRAWN, RECONSENT_REQUIRED)

# The entry point the Student dialog on the Speaking page records (stored lower-case like the older sources; the API also accepts the upper-case name).
STUDENT_SPEAKING_ENTRY = "student_speaking_entry"


def derive(latest_status: str | None, latest_version: str | None, latest_sha256: str | None,
           current_version: str | None, current_sha256: str | None) -> str:
    """The state of ONE audience from its latest append-only row and the text that is current now.

    `current_version is None` means no text is approved for use now (e.g. the Student policy was revoked): a grant is then still reported as GRANTED
    (there is nothing newer to re-consent to); whether it is EFFECTIVE is a separate question answered by the database function."""
    if latest_status is None:
        return NOT_DECIDED
    s = str(latest_status).lower()
    if s == "declined":
        return DECLINED
    if s == "withdrawn":
        return WITHDRAWN
    if s == "granted":
        if current_version is None:
            return GRANTED
        if latest_version != current_version or (latest_sha256 or "").lower() != (current_sha256 or "").lower():
            return RECONSENT_REQUIRED
        return GRANTED
    raise ValueError(f"unknown consent status {latest_status!r}")


def actions(state: str, *, program_open: bool) -> dict:
    """What the management area may offer. Joining needs an open programme (an approved text); withdrawing is ALWAYS possible while granted."""
    if state not in STATES:
        raise ValueError(state)
    return {
        "can_join": program_open and state in (NOT_DECIDED, DECLINED, WITHDRAWN, RECONSENT_REQUIRED),
        "can_decline": program_open and state == NOT_DECIDED,
        "can_withdraw": state in (GRANTED, RECONSENT_REQUIRED),
        "can_view_text": True,
    }


def normalize_source(source: str | None) -> str | None:
    """API input -> stored value. Accepts the upper-case names used in the owner directive (e.g. STUDENT_SPEAKING_ENTRY)."""
    return None if source is None else source.strip().lower()
