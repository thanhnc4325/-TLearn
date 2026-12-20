"""Day 5M (D5): the three ARQ task bodies, run for real as the least-privileged role `tl_app` against a scratch database, with SYNTHETIC rows.

SKIPPED unless TLEARN_SCRATCH_DB_TEST=1 and DATABASE_URL names a scratch database (conftest). The task functions are the production functions
(`app.workers.tasks.*`); they open `AsyncSessionLocal` exactly like the worker does. Nothing external is reachable from the isolated network, so:
  * the FAILURE paths run unmodified (missing file -> the row is marked FAILED by an UPDATE as tl_app);
  * the slide-deck SUCCESS path runs with a deterministic fake embedding provider (no Ollama), so every INSERT the real ingestion makes (slide_pages, slide_chunks,
    chunk_embeddings) and the final UPDATE are executed under tl_app's grants;
  * the speaking submission / turn success paths need Vosk + Ollama and are NOT RUN here (see the report).
The tests assert the role first, so they cannot silently run as a superuser."""
import uuid
from types import SimpleNamespace

import pytest
from conftest import SCRATCH
from sqlalchemy import select, text

from app.db.session import AsyncSessionLocal, engine as app_engine
from app.models.course import Course
from app.models.enums import ChatRole, CourseLevel, SlideDeckStatus, SlideFileType, SpeakingSessionStatus, SpeakingSubmissionStatus, UserRole
from app.models.lesson import ChunkEmbedding, Lesson, SlideChunk, SlideDeck, SlidePage
from app.models.speaking import SpeakingSession, SpeakingSessionTurn, SpeakingSubmission
from app.services.ai import ingestion_service
from app.services.ai.embedding_config import ActiveEmbeddingConfig
from app.services.storage_service import storage_service
from app.workers.tasks import evaluate_speaking_submission_task, process_slide_deck_task, process_speaking_session_turn_task

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


class FakeEmbeddings:
    """Deterministic 1024-dim vectors, no network."""

    async def embed_documents(self, texts):
        return [[(i % 7) / 10.0] * 1024 for i, _ in enumerate(texts)]

    async def embed_query(self, text_):  # pragma: no cover - not used by ingestion
        return [0.0] * 1024


@pytest.fixture(autouse=True)
async def _fresh_pool_per_test():
    """The tasks use the module-level engine (like the worker). pytest-asyncio gives every test its own event loop, so connections pooled by a previous test must not be reused."""
    await app_engine.dispose()
    yield
    await app_engine.dispose()


@pytest.fixture
async def role_is_tl_app(db):
    who = (await db.execute(text("select current_user, (select rolsuper from pg_roles where rolname = current_user)"))).one()
    assert tuple(who) == ("tl_app", False), f"task-body tests must run as the application role, not {tuple(who)}"


async def _lesson(db, make_user):
    teacher = await make_user(UserRole.TEACHER)
    course = Course(title=f"c-{uuid.uuid4().hex[:6]}", description="synthetic", level=CourseLevel.BEGINNER, teacher_id=teacher.id)
    db.add(course)
    await db.flush()
    lesson = Lesson(course_id=course.id, title="l1", order_index=0, description="synthetic", duration_minutes=1)
    db.add(lesson)
    await db.commit()
    return teacher, lesson


def _pdf_bytes() -> bytes:
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Synthetic slide about daily routines. I get up at seven o'clock and I have breakfast with my family every morning before work.")
    data = doc.tobytes()
    doc.close()
    return data


async def test_t1_slide_deck_task_failure_path_marks_the_deck_failed_as_tl_app(db, make_user, role_is_tl_app):
    _, lesson = await _lesson(db, make_user)
    deck = SlideDeck(lesson_id=lesson.id, original_file_path=f"d5m/missing-{uuid.uuid4().hex}.pdf", file_type=SlideFileType.PDF, status=SlideDeckStatus.PROCESSING)
    db.add(deck)
    await db.commit()
    await process_slide_deck_task({}, str(deck.id))
    async with AsyncSessionLocal() as s:
        d = await s.get(SlideDeck, deck.id)
        assert d.status == SlideDeckStatus.FAILED and d.processing_error


async def test_t2_slide_deck_task_success_path_writes_pages_chunks_and_embeddings_as_tl_app(db, make_user, role_is_tl_app, monkeypatch):
    _, lesson = await _lesson(db, make_user)
    rel = storage_service.save_bytes("d5m", f"deck-{uuid.uuid4().hex}.pdf", _pdf_bytes())
    deck = SlideDeck(lesson_id=lesson.id, original_file_path=rel, file_type=SlideFileType.PDF, status=SlideDeckStatus.PROCESSING)
    db.add(deck)
    await db.commit()
    fake = ActiveEmbeddingConfig(provider_name="fake", model="fake-1024", embedding_version="d5m-fake-v1", dimension=1024, provider=FakeEmbeddings())
    monkeypatch.setattr(ingestion_service, "get_ollama_retrieval_identity", lambda: fake)
    await process_slide_deck_task({}, str(deck.id))
    async with AsyncSessionLocal() as s:
        d = await s.get(SlideDeck, deck.id)
        assert d.status == SlideDeckStatus.READY and d.processing_error is None, d.processing_error
        pages = (await s.scalars(select(SlidePage).where(SlidePage.slide_deck_id == deck.id))).all()
        chunks = (await s.scalars(select(SlideChunk).where(SlideChunk.slide_page_id.in_([p.id for p in pages])))).all()
        emb = (await s.scalars(select(ChunkEmbedding).where(ChunkEmbedding.chunk_id.in_([c.id for c in chunks])))).all()
        assert len(pages) == 1 and len(chunks) >= 1 and len(emb) == len(chunks) and all(e.provider == "fake" for e in emb)


async def test_t3_speaking_submission_task_failure_path_marks_failed_and_keeps_the_row_as_tl_app(db, make_user, role_is_tl_app):
    from datetime import UTC, datetime

    student = await make_user(UserRole.STUDENT)
    sub = SpeakingSubmission(user_id=student.id, topic="synthetic topic", audio_file_path=f"d5m/missing-{uuid.uuid4().hex}.webm",
                             status=SpeakingSubmissionStatus.PROCESSING, submitted_at=datetime.now(UTC))
    db.add(sub)
    await db.commit()
    await evaluate_speaking_submission_task({}, str(sub.id))
    async with AsyncSessionLocal() as s:
        row = await s.get(SpeakingSubmission, sub.id)
        assert row.status == SpeakingSubmissionStatus.FAILED and row.processing_error


async def test_t4_speaking_turn_task_failure_path_and_unknown_ids_as_tl_app(db, make_user, role_is_tl_app):
    from datetime import UTC, datetime

    student = await make_user(UserRole.STUDENT)
    sess = SpeakingSession(user_id=student.id, topic="synthetic", level=CourseLevel.BEGINNER, scenario={"stages": [{"name": "warm-up"}]}, current_stage_index=0,
                           status=SpeakingSessionStatus.ACTIVE, started_at=datetime.now(UTC))
    db.add(sess)
    await db.flush()
    turn = SpeakingSessionTurn(session_id=sess.id, turn_index=0, role=ChatRole.USER, status=SpeakingSubmissionStatus.PROCESSING,
                               audio_file_path=f"d5m/missing-{uuid.uuid4().hex}.webm")
    db.add(turn)
    await db.commit()
    await process_speaking_session_turn_task({}, str(turn.id))
    async with AsyncSessionLocal() as s:
        row = await s.get(SpeakingSessionTurn, turn.id)
        assert row.status == SpeakingSubmissionStatus.FAILED
    # unknown ids: the tasks log and return without touching anything
    for fn in (process_slide_deck_task, evaluate_speaking_submission_task, process_speaking_session_turn_task):
        await fn({}, str(uuid.uuid4()))


async def test_t5_the_tasks_never_need_delete_ddl_or_sequence_privileges(db, role_is_tl_app):
    """After the four runs above the server log of the scratch cluster must hold no permission error for tl_app (checked by the harness from the server log);
    here: tl_app really lacks the privileges the tasks must not need."""
    row = (await db.execute(text("select has_table_privilege('tl_app','slide_pages','DELETE'), has_table_privilege('tl_app','chunk_embeddings','DELETE'), "
                                 "has_schema_privilege('tl_app','public','CREATE')"))).one()
    assert tuple(row) == (False, False, False)
