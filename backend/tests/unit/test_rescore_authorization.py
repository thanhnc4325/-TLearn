"""Re-score authorisation rules over fake relationships (owner decision O-10: enrolment is never consent for free-topic audio)."""
import asyncio

import pytest

from app.services.speaking.rescore_authorization import Actor, RescoreForbidden, SubmissionRef, authorize_rescore


class Rel:
    def __init__(self, owned=(), enrolled=(), shares=None, teaches=None):
        self.owned, self.enrolled = set(owned), set(enrolled)   # (teacher, lesson) / (student, lesson)
        self.shares = shares or {}                              # (teacher, submission, student) -> state
        # (student, teacher) pairs with an enrolment in one of the teacher's courses; default: every share in `shares` is in scope
        self.teaches = {(s, t) for (t, _sub, s) in self.shares} if teaches is None else set(teaches)

    async def student_enrolled_in_teachers_course(self, s, t):
        return (s, t) in self.teaches

    async def teacher_owns_course_of_lesson(self, t, lesson):
        return (t, lesson) in self.owned

    async def student_enrolled_in_course_of_lesson(self, s, lesson):
        return (s, lesson) in self.enrolled

    async def share_state(self, t, sub, s):
        return self.shares.get((t, sub, s), "none")


T1 = Actor("t1", "teacher", True, True)
SUB_COURSE = SubmissionRef("s1", "stu", "lesson-1")
SUB_FREE = SubmissionRef("s2", "stu", None)
ENROLLED = {("stu", "lesson-1")}


def az(actor, sub, rel, **kw):
    return asyncio.run(authorize_rescore(actor, sub, rel, **kw))


def code_of(actor, sub, rel, **kw):
    with pytest.raises(RescoreForbidden) as e:
        az(actor, sub, rel, **kw)
    return e.value.code


def test_course_owner_may_rescore_a_course_submission_of_an_enrolled_student():
    assert az(T1, SUB_COURSE, Rel(owned={("t1", "lesson-1")}, enrolled=ENROLLED)) == "course_owner"


def test_course_owner_is_refused_when_the_student_is_not_enrolled_in_that_course():
    assert code_of(T1, SUB_COURSE, Rel(owned={("t1", "lesson-1")})) == "student_not_enrolled"


def test_other_teacher_cannot_rescore_a_course_submission_even_with_an_active_share_or_enrolment_elsewhere():
    rel = Rel(owned={("t2", "lesson-1")}, enrolled=ENROLLED, shares={("t1", "s1", "stu"): "active"})
    assert code_of(T1, SUB_COURSE, rel, allow_free_topic_sharing=True) == "not_course_owner"


def test_free_topic_is_refused_while_the_flag_is_off_even_with_an_active_share():
    rel = Rel(enrolled={("stu", "x")}, shares={("t1", "s2", "stu"): "active"})
    assert code_of(T1, SUB_FREE, rel) == "free_topic_disabled"


def test_enrolment_alone_never_grants_free_topic_access():
    rel = Rel(owned={("t1", "lesson-1")}, enrolled=ENROLLED, teaches={("stu", "t1")})
    assert code_of(T1, SUB_FREE, rel, allow_free_topic_sharing=True) == "no_share"


def test_free_topic_requires_an_active_student_share_for_this_exact_submission_and_teacher():
    assert az(T1, SUB_FREE, Rel(shares={("t1", "s2", "stu"): "active"}), allow_free_topic_sharing=True) == "student_share"
    # a share for another teacher, another submission or another student does not apply
    assert code_of(T1, SUB_FREE, Rel(shares={("t2", "s2", "stu"): "active"}, teaches={("stu", "t1")}), allow_free_topic_sharing=True) == "no_share"
    assert code_of(T1, SUB_FREE, Rel(shares={("t1", "s9", "stu"): "active"}, teaches={("stu", "t1")}), allow_free_topic_sharing=True) == "no_share"
    assert code_of(T1, SUB_FREE, Rel(shares={("t1", "s2", "other"): "active"}, teaches={("stu", "t1")}), allow_free_topic_sharing=True) == "no_share"


@pytest.mark.parametrize("state,code", [("expired", "share_expired"), ("revoked", "share_revoked"), ("none", "no_share")])
def test_expired_revoked_and_missing_shares_are_refused(state, code):
    assert code_of(T1, SUB_FREE, Rel(shares={("t1", "s2", "stu"): state}), allow_free_topic_sharing=True) == code


def test_students_inactive_and_unactivated_teachers_cannot_rescore():
    rel = Rel(owned={("t1", "lesson-1")}, enrolled=ENROLLED)
    assert code_of(Actor("stu2", "student", True, True), SUB_COURSE, rel) == "role"
    assert code_of(Actor("t1", "teacher", False, True), SUB_COURSE, rel) == "inactive"
    assert code_of(Actor("t1", "teacher", True, False), SUB_COURSE, rel) == "not_activated"


def test_nobody_rescores_their_own_submission_through_this_flow():
    own = SubmissionRef("s9", "t1", "lesson-1")
    assert code_of(T1, own, Rel(owned={("t1", "lesson-1")})) == "own_submission"
    assert code_of(Actor("a1", "admin", True, True), SubmissionRef("s9", "a1", None), Rel()) == "own_submission"


def test_admin_may_rescore_any_other_users_submission():
    assert az(Actor("a1", "admin", True, True), SUB_FREE, Rel()) == "admin"


def test_a_share_only_counts_while_the_student_is_still_in_a_course_of_that_teacher():
    shares = {("t1", "s2", "stu"): "active"}
    assert code_of(T1, SUB_FREE, Rel(shares=shares, teaches=set()), allow_free_topic_sharing=True) == "outside_course_scope"
    assert code_of(T1, SUB_FREE, Rel(shares=shares, teaches={("stu", "t2")}), allow_free_topic_sharing=True) == "outside_course_scope"
    assert az(T1, SUB_FREE, Rel(shares=shares, teaches={("stu", "t1")}), allow_free_topic_sharing=True) == "student_share"


def test_enrolment_without_a_share_is_still_no_share():
    assert code_of(T1, SUB_FREE, Rel(teaches={("stu", "t1")}), allow_free_topic_sharing=True) == "no_share"
