from fastapi import APIRouter

from app.core.config import get_settings

from app.api.v1 import (
    admin,
    admin_ai,
    admin_ai_center,
    admin_registry,
    analytics,
    assignments,
    auth,
    chat,
    courses,
    lessons,
    progress,
    speaking,
    speaking_ai,
    speaking_content,
    speaking_review,
    speaking_sessions,
    support,
    training_admin,
    training_student,
    training_teacher,
)

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(courses.router)
api_router.include_router(lessons.router)
api_router.include_router(chat.router)
api_router.include_router(progress.router)
api_router.include_router(assignments.router)
api_router.include_router(analytics.router)
api_router.include_router(speaking.router)
api_router.include_router(speaking_ai.router)   # every route flag-gated (core/ai_scoring_flags.py, all OFF)
api_router.include_router(speaking_content.router)
api_router.include_router(speaking_sessions.router)
api_router.include_router(speaking_review.router)      # Student progress, Teacher queue, Admin decision of a Speaking submission; not gated by the Training Data flag
api_router.include_router(support.router)
api_router.include_router(admin.router)
api_router.include_router(admin_ai.router)

# Feature-flagged (default OFF): needs the model-registry migrations, which are not applied yet.
if get_settings().model_registry_api_enabled:
    api_router.include_router(admin_registry.router)

# Feature-flagged (default OFF): the Admin AI Center needs migration n5j0f2h4c6e8 (audit + evaluation request tables) on top of the registry chain.
if get_settings().ai_center_api_enabled:
    api_router.include_router(admin_ai_center.router)

if getattr(get_settings(), "capture_v2_enabled", False):
    from app.api.v1 import capture

    api_router.include_router(capture.router)

if getattr(get_settings(), "synthetic_gold_enabled", False):
    from app.api.v1 import synthetic_gold

    api_router.include_router(synthetic_gold.teacher_router)
    api_router.include_router(synthetic_gold.admin_router)

# Feature-flagged (default OFF): the training-data tables come from the unapplied migration chain.
if get_settings().training_data_api_enabled:
    api_router.include_router(training_admin.router)
    api_router.include_router(training_teacher.router)
    api_router.include_router(training_student.router)
    api_router.include_router(training_student.overview_router)
    api_router.include_router(training_student.participation_router)
