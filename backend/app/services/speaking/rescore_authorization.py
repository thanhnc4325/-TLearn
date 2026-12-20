"""Who may re-score whose submission (production program, Slice 7). Pure rules over verifiable relationships; no database access here.

Owner-approved rules (O-10, supersedes the earlier enrolment-based draft):
  * actor must be an ACTIVE teacher with an ACTIVATED account (or an admin); nobody can re-score their own submission;
  * lesson-bound submission: the actor must own THAT submission's course (Lesson -> Course.teacher_id) AND the submission's owner must be enrolled in that course;
  * free-topic submission (lesson_id NULL): the student must ALSO still be enrolled in a course of this teacher (O-13 scope, re-checked per request), and ONLY an explicit, active, student-created share row for exactly this submission and this teacher
    (`speaking_submission_shares`; not revoked, not expired). Course enrolment is NEVER consent for private free-practice audio. It is also behind a
    separate feature flag (`allow_free_topic_sharing`, default off) and is evaluated on every request;
  * admin: allowed for any other user's submission (existing explicit Admin policy);
  * no global teacher access exists anywhere in this module.
"""

from dataclasses import dataclass
from typing import Protocol


class RescoreForbidden(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class Relationships(Protocol):
    async def teacher_owns_course_of_lesson(self, teacher_id: str, lesson_id: str) -> bool: ...
    async def student_enrolled_in_course_of_lesson(self, student_id: str, lesson_id: str) -> bool: ...
    async def student_enrolled_in_teachers_course(self, student_id: str, teacher_id: str) -> bool:
        """O-13 scope, re-checked on every request: the student is (still) enrolled in a course of this teacher. Never consent by itself."""
        ...

    async def share_state(self, teacher_id: str, submission_id: str, student_id: str) -> str:
        """One of "active", "expired", "revoked", "none" for the newest share row of (submission, teacher, student)."""
        ...


@dataclass(frozen=True)
class Actor:
    user_id: str
    role: str                 # "teacher" | "admin" | "student" (string values of UserRole)
    is_active: bool
    account_activated: bool   # AccountStatus.ACTIVE


@dataclass(frozen=True)
class SubmissionRef:
    submission_id: str
    owner_id: str
    lesson_id: str | None


async def authorize_rescore(actor: Actor, sub: SubmissionRef, rel: Relationships, *, allow_free_topic_sharing: bool = False) -> str:
    """Returns the reason code that granted access ("admin", "course_owner", "student_share") or raises RescoreForbidden."""
    if not actor.is_active:
        raise RescoreForbidden("inactive", "Tài khoản không hoạt động.")
    if actor.role not in ("teacher", "admin"):
        raise RescoreForbidden("role", "Chỉ giáo viên hoặc quản trị viên được chấm lại.")
    if actor.role == "teacher" and not actor.account_activated:
        raise RescoreForbidden("not_activated", "Tài khoản chưa được kích hoạt.")
    if actor.user_id == sub.owner_id:
        raise RescoreForbidden("own_submission", "Không thể chấm lại bài của chính mình bằng luồng này.")
    if actor.role == "admin":
        return "admin"
    if sub.lesson_id is not None:
        if not await rel.teacher_owns_course_of_lesson(actor.user_id, sub.lesson_id):
            raise RescoreForbidden("not_course_owner", "Bạn không có quyền với bài nộp này.")
        if not await rel.student_enrolled_in_course_of_lesson(sub.owner_id, sub.lesson_id):
            raise RescoreForbidden("student_not_enrolled", "Học viên không thuộc khóa học này.")
        return "course_owner"
    if not allow_free_topic_sharing:
        raise RescoreForbidden("free_topic_disabled", "Chấm lại bài luyện tập tự do chưa được bật.")
    # O-13: the share is only valid while the teacher still teaches a course the student is enrolled in (scope), AND the student's share row is active (consent)
    if not await rel.student_enrolled_in_teachers_course(sub.owner_id, actor.user_id):
        raise RescoreForbidden("outside_course_scope", "Học viên không thuộc khóa học của bạn.")
    state = await rel.share_state(actor.user_id, sub.submission_id, sub.owner_id)
    if state == "active":
        return "student_share"
    raise RescoreForbidden({"expired": "share_expired", "revoked": "share_revoked"}.get(state, "no_share"), "Học viên chưa chia sẻ bài này với bạn.")
