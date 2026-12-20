"""AI Center (admin) routes — AI_CENTER_IMPLEMENTATION_PLAN.md §2.1.
Deliberately a NEW, separate router from `admin.py` (users/stats/support
requests, untouched by this feature). Every route requires
`require_role(UserRole.ADMIN)`, enforced here in the backend -- there is
no frontend-only gate."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.admin_ai import (
    AiAnalyticsOut,
    AiDocumentDetailOut,
    AiDocumentListOut,
    AiDocumentOut,
    AiJobListOut,
    AiOverviewOut,
    RagEvalRequest,
    RagEvalResultOut,
)
from app.services import admin_ai_service
from app.services.ai.ollama_chat_provider import get_ollama_chat_provider

router = APIRouter(prefix="/admin/ai", tags=["admin-ai"])


@router.get("/overview", response_model=AiOverviewOut)
async def get_ai_overview(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AiOverviewOut:
    return await admin_ai_service.get_overview(db)


@router.get("/documents", response_model=AiDocumentListOut)
async def list_ai_documents(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AiDocumentListOut:
    return await admin_ai_service.list_documents(db, page=page, page_size=page_size)


@router.get("/documents/{deck_id}", response_model=AiDocumentDetailOut)
async def get_ai_document_detail(
    deck_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AiDocumentDetailOut:
    return await admin_ai_service.get_document_detail(db, deck_id=deck_id)


@router.post("/documents/{deck_id}/retry", response_model=AiDocumentOut)
async def retry_ai_document(
    deck_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AiDocumentOut:
    return await admin_ai_service.retry_document(db, deck_id=deck_id)


@router.get("/analytics", response_model=AiAnalyticsOut)
async def get_ai_analytics(
    days: int = Query(default=30, ge=7, le=180),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AiAnalyticsOut:
    return await admin_ai_service.get_analytics(db, days=days)


@router.get("/jobs", response_model=AiJobListOut)
async def list_ai_jobs(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AiJobListOut:
    return await admin_ai_service.list_recent_jobs(db)


@router.post("/rag-eval/query", response_model=RagEvalResultOut)
async def run_ai_rag_eval_query(
    payload: RagEvalRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> RagEvalResultOut:
    return await admin_ai_service.run_rag_evaluation(
        db,
        lesson_id=payload.lesson_id,
        query=payload.query,
        top_k=payload.top_k,
        generate_answer=payload.generate_answer,
        admin_user_id=current_user.id,
        chat_provider=get_ollama_chat_provider() if payload.generate_answer else None,
    )
