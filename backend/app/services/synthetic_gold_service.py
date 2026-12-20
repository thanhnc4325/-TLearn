"""Synthetic gold-label workflow (Round 7). Teachers label developer-made TTS recordings: two independent BLIND annotations, adjudication when they disagree by more than 10 %,
Admin approval, versioned + locked datasets with leakage-safe splits. The rules are the pure ones of `gold_labels` (reused), enforced again by database triggers (migration t2p6l8n0i2k4).

Hard limits: the model (qwen3:8b) output is never stored or shown here; nothing in this module touches students, consent or the D9 guards; datasets are labelled `synthetic_research`
(never production gold, never evidence of model quality, never real speech)."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import UserRole
from app.models.synthetic_gold import SyntheticGoldAnnotation as Ann
from app.models.synthetic_gold import SyntheticGoldAnnotatorRegistry as Registry
from app.models.synthetic_gold import SyntheticGoldAssignment as Assignment
from app.models.synthetic_gold import SyntheticGoldAudit as Audit
from app.models.synthetic_gold import SyntheticGoldGuideAck as GuideAck
from app.models.synthetic_gold import SyntheticGoldSkip as Skip
from app.models.synthetic_gold import SyntheticGoldDatasetMember as Member
from app.models.synthetic_gold import SyntheticGoldDatasetVersion as Version
from app.models.synthetic_gold import SyntheticGoldItem as Item
from app.models.user import User
from app.services import gold_labels as gl
from app.services.training_data import domain
from app.services.training_data.audio_store import training_root
from app.services.training_data.domain import DomainError

MAX_AUDIO = 5 * 1024 * 1024
LABEL_KIND = "synthetic_research"
SUBDIR = "synthetic_gold"
HUMAN_KINDS = ("human_teacher", "human_admin")
DEMO_BATCH_MARKERS = ("WORKFLOW-DEMO", "UI-TEST")
DEMO_DATASET_PREFIX = "WORKFLOW-DEMO"
RUBRIC_VERSION = "speaking_eval_v1"
GUIDE_VERSION = "2026-11-17.1"   # docs/final_acceptance/ROUND9_TEACHER_LABELLING_GUIDE_20261117.md


def _audit(db: AsyncSession, actor: User, action: str, *, item_id: uuid.UUID | None = None, version_id: uuid.UUID | None = None, detail: dict | None = None) -> None:
    """Append-only workflow audit event, written in the SAME transaction as the change it records. Never contains scores, audio or any model output."""
    db.add(Audit(actor_user_id=actor.id, actor_role=actor.role.value if hasattr(actor.role, "value") else str(actor.role), action=action, item_id=item_id, version_id=version_id, detail=detail or {}))


async def annotator_kinds(db: AsyncSession) -> dict[str, str]:
    """user id -> latest Admin attestation kind (human_teacher / human_admin / scripted_demo). Users without a row are 'unregistered'."""
    rows = (await db.scalars(select(Registry).order_by(Registry.declared_at, Registry.id))).all()
    out: dict[str, str] = {}
    for r in rows:
        out[str(r.user_id)] = r.kind
    return out


async def _active_assignments(db: AsyncSession) -> dict[str, set[str]]:
    """item id -> teacher ids with an active assignment (latest row per item+teacher is 'assign')."""
    latest: dict[tuple[str, str], str] = {}
    for a in (await db.scalars(select(Assignment).order_by(Assignment.created_at, Assignment.id))).all():
        latest[(str(a.item_id), str(a.teacher_id))] = a.action
    out: dict[str, set[str]] = {}
    for (iid, tid), act in latest.items():
        if act == "assign":
            out.setdefault(iid, set()).add(tid)
    return out


async def _acked(db: AsyncSession, user_id: uuid.UUID) -> bool:
    return (await db.scalar(select(func.count()).select_from(GuideAck).where(GuideAck.user_id == user_id, GuideAck.guide_version == GUIDE_VERSION))) > 0


async def _skipped_by(db: AsyncSession, user_id: uuid.UUID) -> set[str]:
    return {str(x) for x in (await db.scalars(select(Skip.item_id).where(Skip.teacher_id == user_id))).all()}


def _may_see(item: Item, teacher: User, kind: str, assigned: dict[str, set[str]], skipped: set[str]) -> bool:
    """Visibility of an undecided item to a teacher. Research items: attested human teachers only, honouring assignments and skips. Demo/UI-test items: scripted-demo accounts only."""
    if str(item.id) in skipped:
        return False
    if item.usage_restriction == "research":
        if kind != "human_teacher":
            return False
        who = assigned.get(str(item.id))
        return not who or str(teacher.id) in who
    return kind == "scripted_demo"


def _may_adjudicate_see(item: Item, kind: str) -> bool:
    return kind in HUMAN_KINDS or (item.usage_restriction != "research" and kind == "scripted_demo")


def _need(user: User, role: UserRole) -> None:
    if user.role != role or not user.is_active:
        raise DomainError("forbidden", "not allowed")


def _scores(a: Ann) -> dict[str, float]:
    return {"content": float(a.content), "grammar": float(a.grammar), "vocabulary": float(a.vocabulary), "fluency": float(a.fluency)}


async def _annotations(db: AsyncSession, item_id: uuid.UUID) -> list[Ann]:
    return list((await db.scalars(select(Ann).where(Ann.item_id == item_id).order_by(Ann.created_at, Ann.version))).all())


def _case(item: Item, anns: list[Ann]) -> gl.Case:
    # The rule engine is reused as is; the flags below only select its rules (synthetic items have no student owner and need no consent).
    return gl.Case(sample_id=str(item.id), owner_student_id="", cefr_level=item.cefr_level, topic=item.topic, consented=True, real_speech=True,
                   rejected_reason=item.rejected_reason,
                   annotations=[gl.Annotation(str(a.annotator_user_id), gl.Round(a.round), _scores(a), a.version, a.created_at.isoformat()) for a in anns])


async def item_status(db: AsyncSession, item: Item) -> str:
    if item.approved_at is not None:
        return "approved"
    return gl.status_of(_case(item, await _annotations(db, item.id))).value


# ------------------------------------------------------------------ items (Admin)
async def create_item(db: AsyncSession, *, admin: User, batch: str, cefr_level: str, topic: str, script_group: str, reference_transcript: str, voice: str,
                      design_intent: dict, audio: bytes, filename: str = "item.wav") -> Item:
    _need(admin, UserRole.ADMIN)
    if cefr_level not in gl.CEFR_LEVELS:
        raise DomainError("bad_level", "cefr_level must be A1-C2")
    if not audio or len(audio) > MAX_AUDIO or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        raise DomainError("bad_audio", "a WAV file up to 5 MB is required")
    sha = hashlib.sha256(audio).hexdigest()
    if await db.scalar(select(Item.id).where(Item.audio_sha256 == sha)):
        raise DomainError("duplicate_audio", "this recording already exists")
    rel = f"{SUBDIR}/{sha}.wav"
    dest = training_root() / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        dest.write_bytes(audio)
    item = Item(batch=batch.strip(), cefr_level=cefr_level, topic=topic.strip(), script_group=script_group.strip(), reference_transcript=reference_transcript.strip(),
                audio_ref=rel, audio_sha256=sha, voice=voice, design_intent=design_intent or {}, provenance="synthetic_tts", created_by=admin.id,
                usage_restriction="workflow_demo_only" if any(m in batch.upper() for m in DEMO_BATCH_MARKERS) else "research")
    db.add(item)
    await db.flush()
    _audit(db, admin, "item_created", item_id=item.id, detail={"batch": item.batch, "cefr_level": cefr_level, "usage_restriction": item.usage_restriction})
    await db.commit()
    return item


def audio_path(item: Item) -> Path:
    from app.services.training_data.audio_store import resolve_audio_path

    return resolve_audio_path(item.audio_ref)


# ------------------------------------------------------------------ labeling (Teacher)
def _blind_view(item: Item) -> dict:
    """What a labeler may see: level, topic, the reference transcript, the audio. NEVER the design intent, a peer's scores or any model output."""
    return {"id": str(item.id), "cefr_level": item.cefr_level, "topic": item.topic, "reference_transcript": item.reference_transcript}


async def queue(db: AsyncSession, teacher: User) -> list[dict]:
    _need(teacher, UserRole.TEACHER)
    items = (await db.scalars(select(Item).where(Item.rejected_at.is_(None), Item.approved_at.is_(None)).order_by(Item.created_at, Item.id))).all()
    kind = (await annotator_kinds(db)).get(str(teacher.id), "unregistered")
    assigned, skipped = await _active_assignments(db), await _skipped_by(db, teacher.id)
    out = []
    for it in items:
        if not _may_see(it, teacher, kind, assigned, skipped):
            continue
        anns = await _annotations(db, it.id)
        if any(str(a.annotator_user_id) == str(teacher.id) for a in anns):
            continue
        st = gl.status_of(_case(it, anns))
        if st is gl.CaseStatus.AWAITING_FIRST:
            out.append({**_blind_view(it), "round": "first"})
        elif st is gl.CaseStatus.AWAITING_SECOND:
            out.append({**_blind_view(it), "round": "second"})
    return out


async def adjudication_queue(db: AsyncSession, user: User) -> list[dict]:
    if user.role not in (UserRole.TEACHER, UserRole.ADMIN):
        raise DomainError("forbidden", "not allowed")
    items = (await db.scalars(select(Item).where(Item.rejected_at.is_(None), Item.approved_at.is_(None)).order_by(Item.created_at, Item.id))).all()
    kinds = await annotator_kinds(db)
    out = []
    for it in items:
        anns = await _annotations(db, it.id)
        if any(str(a.annotator_user_id) == str(user.id) for a in anns if a.round != "adjudication"):
            continue
        if not _may_adjudicate_see(it, kinds.get(str(user.id), "unregistered")):
            continue
        if gl.status_of(_case(it, anns)) is gl.CaseStatus.NEEDS_ADJUDICATION:
            out.append({**_blind_view(it), "round": "adjudication", "annotations": [{"round": a.round, "scores": _scores(a), "comment": a.comment} for a in anns]})
    return out


async def get_for_teacher(db: AsyncSession, teacher: User, item_id: uuid.UUID) -> dict:
    """404-style refusal unless the item is in this teacher's queue, adjudication queue, or already annotated by them. Peer scores only AFTER the teacher's own submission."""
    _need(teacher, UserRole.TEACHER)
    item = await db.get(Item, item_id)
    if item is None:
        raise DomainError("not_found", "not found")
    anns = await _annotations(db, item.id)
    mine = [a for a in anns if str(a.annotator_user_id) == str(teacher.id)]
    st = gl.status_of(_case(item, anns))
    kind = (await annotator_kinds(db)).get(str(teacher.id), "unregistered")
    if not mine and not _may_see(item, teacher, kind, await _active_assignments(db), await _skipped_by(db, teacher.id)) and not (st is gl.CaseStatus.NEEDS_ADJUDICATION and _may_adjudicate_see(item, kind)):
        raise DomainError("not_found", "not found")
    eligible = bool(mine) or st in (gl.CaseStatus.AWAITING_FIRST, gl.CaseStatus.AWAITING_SECOND, gl.CaseStatus.NEEDS_ADJUDICATION)
    if not eligible:
        raise DomainError("not_found", "not found")
    view = {**_blind_view(item), "status": await item_status(db, item),
            "my_annotations": [{"round": a.round, "version": a.version, "scores": _scores(a), "comment": a.comment} for a in mine]}
    if mine and gl.visible_to(_case(item, anns), str(teacher.id), what="peer_scores"):
        view["peer_annotations"] = [{"round": a.round, "scores": _scores(a)} for a in anns if str(a.annotator_user_id) != str(teacher.id)]
    return view


async def annotate(db: AsyncSession, user: User, item_id: uuid.UUID, scores: dict, comment: str | None = None, *, adjudicate: bool = False, reason: str | None = None) -> dict:
    item = await db.get(Item, item_id)
    if item is None:
        raise DomainError("not_found", "not found")
    try:
        gl.validate_scores(scores)
    except gl.GoldError as exc:
        raise DomainError(exc.code, str(exc)) from exc
    anns = await _annotations(db, item.id)
    case = _case(item, anns)
    me = str(user.id)
    if item.usage_restriction == "research":
        kind = (await annotator_kinds(db)).get(me, "unregistered")
        if kind not in HUMAN_KINDS or (kind == "human_admin" and not adjudicate):
            raise DomainError("not_attested_human", "only an Admin-attested human teacher can label a research item")
        if not adjudicate and not await _acked(db, user.id):
            raise DomainError("guide_not_acknowledged", "read and acknowledge the labelling guide first")
    if adjudicate:
        if user.role not in (UserRole.TEACHER, UserRole.ADMIN):
            raise DomainError("forbidden", "not allowed")
        if not (reason or "").strip():
            raise DomainError("reason_required", "an adjudication needs a reason")
        rnd = gl.Round.ADJUDICATION
    else:
        _need(user, UserRole.TEACHER)
        mine = [a for a in anns if str(a.annotator_user_id) == me and a.round != "adjudication"]
        if mine:
            rnd = gl.Round(mine[-1].round)  # a correction is a new version in the SAME round
        else:
            rnd = gl.Round.FIRST if not any(a.round == "first" for a in anns) else gl.Round.SECOND
    version = 1 + max([a.version for a in anns if str(a.annotator_user_id) == me and a.round == rnd.value], default=0)
    if version == 1:
        try:
            gl.can_annotate(case, me, rnd, require_independence=False)
        except gl.GoldError as exc:
            raise DomainError(exc.code, str(exc)) from exc
    row = Ann(item_id=item.id, annotator_user_id=user.id, round=rnd.value, version=version, comment=(comment or None), reason=(reason or None),
              content=scores["content"], grammar=scores["grammar"], vocabulary=scores["vocabulary"], fluency=scores["fluency"])
    db.add(row)
    _audit(db, user, "annotation_added", item_id=item.id, detail={"round": rnd.value, "version": version, "rubric_version": RUBRIC_VERSION})
    await db.commit()
    return {"id": str(item.id), "round": rnd.value, "version": version}


# ------------------------------------------------------------------ Admin: review, approval
async def admin_items(db: AsyncSession, admin: User) -> list[dict]:
    _need(admin, UserRole.ADMIN)
    out = []
    for it in (await db.scalars(select(Item).order_by(Item.created_at, Item.id))).all():
        anns = await _annotations(db, it.id)
        out.append({**_blind_view(it), "usage_restriction": it.usage_restriction, "batch": it.batch, "script_group": it.script_group, "voice": it.voice, "design_intent": it.design_intent, "status": await item_status(db, it),
                    "annotations": [{"annotator": str(a.annotator_user_id), "round": a.round, "version": a.version, "scores": _scores(a), "comment": a.comment, "reason": a.reason} for a in anns],
                    "final_scores": it.finalised_scores})
    return out


async def decide(db: AsyncSession, admin: User, item_id: uuid.UUID, decision: str, reason: str | None) -> dict:
    _need(admin, UserRole.ADMIN)
    item = await db.get(Item, item_id, with_for_update=True)
    if item is None:
        raise DomainError("not_found", "not found")
    if item.approved_at or item.rejected_at:
        raise DomainError("final", "the decision is final")
    if decision == "reject":
        if not (reason or "").strip():
            raise DomainError("reason_required", "a rejection needs a reason")
        item.rejected_reason, item.rejected_at = reason.strip(), datetime.now(UTC)
        _audit(db, admin, "item_rejected", item_id=item.id, detail={"reason_given": True})
    elif decision == "approve":
        anns = await _annotations(db, item.id)
        case = _case(item, anns)
        try:
            final = gl.final_scores(case)
        except gl.GoldError as exc:
            raise DomainError("not_final", f"cannot approve: {exc}") from exc
        item.finalised_scores, item.approved_by, item.approved_at = final, admin.id, datetime.now(UTC)
        _audit(db, admin, "item_approved", item_id=item.id, detail={"annotations": len(anns), "adjudicated": any(a.round == "adjudication" for a in anns)})
    else:
        raise DomainError("bad_decision", "decision must be approve or reject")
    await db.commit()
    return {"id": str(item.id), "status": await item_status(db, item)}


async def coverage(db: AsyncSession, admin: User) -> dict:
    _need(admin, UserRole.ADMIN)
    items = (await db.scalars(select(Item))).all()
    approved = [i for i in items if i.approved_at]
    by_level = {lv: sum(1 for i in approved if i.cefr_level == lv) for lv in gl.CEFR_LEVELS}
    return {"items": len(items), "approved": len(approved), "rejected": sum(1 for i in items if i.rejected_at), "approved_by_level": by_level,
            "topics": len({i.topic for i in approved}), "label_kind": LABEL_KIND,
            "note": "synthetic research data: not real speech, not production gold, not evidence of model quality"}


# ------------------------------------------------------------------ datasets (Admin)
async def create_version(db: AsyncSession, admin: User, name: str) -> Version:
    _need(admin, UserRole.ADMIN)
    n = (await db.scalar(select(func.coalesce(func.max(Version.version_no), 0)).where(Version.name == name))) + 1
    v = Version(name=name.strip(), version_no=n, created_by=admin.id)
    db.add(v)
    await db.flush()
    _audit(db, admin, "version_created", version_id=v.id, detail={"name": v.name, "version_no": n})
    await db.commit()
    return v


async def add_members(db: AsyncSession, admin: User, version_id: uuid.UUID, item_ids: list[uuid.UUID]) -> dict:
    _need(admin, UserRole.ADMIN)
    v = await db.get(Version, version_id)
    if v is None or v.status != "draft":
        raise DomainError("bad_state", "the version is not a draft")
    added, refused = 0, []
    for iid in item_ids:
        it = await db.get(Item, iid)
        if it is None:
            refused.append({"id": str(iid), "code": "not_found"})
        elif it.approved_at is None:
            refused.append({"id": str(iid), "code": "not_approved"})
        elif await db.get(Member, (version_id, iid)):
            refused.append({"id": str(iid), "code": "already_member"})
        elif it.usage_restriction == "workflow_demo_only" and not v.name.startswith(DEMO_DATASET_PREFIX):
            refused.append({"id": str(iid), "code": "workflow_demo_only"})
        else:
            db.add(Member(version_id=version_id, item_id=iid, final_scores=it.finalised_scores))
            added += 1
    _audit(db, admin, "members_added", version_id=version_id, detail={"added": added, "refused": len(refused)})
    await db.commit()
    return {"added": added, "refused": refused}


def suggest_seed(groups: list[str], ratios: dict[str, float], limit: int = 500) -> int | None:
    """The first seed whose deterministic group split leaves no requested split empty (so a locked dataset never silently lacks a split)."""
    for seed in range(1, limit + 1):
        try:
            domain.assign_splits([(g, g) for g in groups], ratios=ratios, seed=seed)
            return seed
        except DomainError:
            continue
    return None


def _content_sha(rows: list, seed: int, ratios: dict) -> str:
    """The dataset hash: one definition used both when a version is locked and when it is exported/verified, so they can never drift apart."""
    canon = [{"audio_sha256": i.audio_sha256, "split": m.split, "scores": m.final_scores, "transcript": i.reference_transcript, "cefr": i.cefr_level, "group": i.script_group} for m, i in rows]
    return hashlib.sha256(json.dumps({"label_kind": LABEL_KIND, "seed": seed, "ratios": ratios, "rows": canon}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def export_version(db: AsyncSession, admin: User, version_id: uuid.UUID) -> dict:
    """Read-only export manifest of a LOCKED synthetic dataset version: rows (reference text + approved human scores + split + provenance, never audio), the stored hash, the
    hash recomputed from the rows now (so tampering or drift is visible), and a split-leakage check. Writes only an audit event. It does not create an AI Center dataset: loading
    records into the training/evaluation datasets is a separate controlled operation that needs the owner's data approval."""
    _need(admin, UserRole.ADMIN)
    v = await db.get(Version, version_id)
    if v is None:
        raise DomainError("not_found", "not found")
    if v.status != "locked" or not v.content_sha256:
        raise DomainError("not_locked", "only a locked dataset version can be exported")
    rows = (await db.execute(select(Member, Item).join(Item, Item.id == Member.item_id).where(Member.version_id == version_id).order_by(Item.audio_sha256))).all()
    recomputed = _content_sha(rows, v.seed, v.ratios)
    split_of_group: dict[str, set[str]] = {}
    for m, i in rows:
        split_of_group.setdefault(i.script_group, set()).add(m.split)
    leaking = sorted(g for g, sp in split_of_group.items() if len(sp) > 1)
    demo = v.name.startswith(DEMO_DATASET_PREFIX)
    counts: dict[str, int] = {}
    for m, _ in rows:
        counts[m.split] = counts.get(m.split, 0) + 1
    _audit(db, admin, "version_exported", version_id=v.id, detail={"members": len(rows), "content_sha256": v.content_sha256, "hash_verified": recomputed == v.content_sha256})
    await db.commit()
    return {
        "version": {"id": str(v.id), "name": v.name, "version_no": v.version_no, "label_kind": v.label_kind, "seed": v.seed, "ratios": v.ratios},
        "content_sha256": v.content_sha256, "recomputed_sha256": recomputed, "hash_verified": recomputed == v.content_sha256,
        "members": len(rows), "split_counts": counts, "split_leakage_groups": leaking,
        "eligible_for_evaluation": (recomputed == v.content_sha256) and not leaking and not demo,
        "workflow_demo_only": demo,
        "caveat": "Synthetic TTS research data (label kind synthetic_research). Evidence about behaviour on synthetic speech only; not real student speech and not a statement of production quality.",
        "rows": [{"item_id": str(i.id), "audio_sha256": i.audio_sha256, "split": m.split, "cefr_level": i.cefr_level, "topic": i.topic, "script_group": i.script_group,
                  "voice": i.voice, "reference_transcript": i.reference_transcript, "scores": m.final_scores, "usage_restriction": i.usage_restriction} for m, i in rows],
    }


async def lock_version(db: AsyncSession, admin: User, version_id: uuid.UUID, ratios: dict[str, float], seed: int | None = None) -> dict:
    _need(admin, UserRole.ADMIN)
    v = await db.get(Version, version_id, with_for_update=True)
    if v is None or v.status != "draft":
        raise DomainError("bad_state", "the version is not a draft")
    rows = (await db.execute(select(Member, Item).join(Item, Item.id == Member.item_id).where(Member.version_id == version_id).order_by(Item.audio_sha256))).all()
    if not rows:
        raise DomainError("empty", "nothing to lock")
    groups = sorted({i.script_group for _, i in rows})
    if seed is None:
        seed = suggest_seed(groups, ratios)
        if seed is None:
            raise DomainError("insufficient_data", f"{len(groups)} script group(s) cannot fill every requested split; add data or change ratios")
    assigned = domain.assign_splits([(str(i.id), i.script_group) for _, i in rows], ratios=ratios, seed=seed)
    for m, i in rows:
        m.split = assigned[str(i.id)].value
    await db.flush()
    sha = _content_sha(rows, seed, ratios)
    if not v.name.startswith(DEMO_DATASET_PREFIX):
        kinds = await annotator_kinds(db)
        for _, i in rows:
            for a in await _annotations(db, i.id):
                if kinds.get(str(a.annotator_user_id), "unregistered") not in HUMAN_KINDS:
                    raise DomainError("not_human_labelled", "every annotator of every member must be an Admin-attested human; scripted or unregistered accounts are refused")
    v.status, v.seed, v.ratios, v.content_sha256, v.locked_by, v.locked_at = "locked", seed, ratios, sha, admin.id, datetime.now(UTC)
    _audit(db, admin, "version_locked", version_id=v.id, detail={"members": len(rows), "seed": seed, "content_sha256": sha})
    await db.commit()
    counts: dict[str, int] = {}
    for m, _ in rows:
        counts[m.split] = counts.get(m.split, 0) + 1
    return {"id": str(v.id), "status": "locked", "content_sha256": sha, "seed": seed, "split_counts": counts, "label_kind": LABEL_KIND, "members": len(rows)}


async def versions(db: AsyncSession, admin: User) -> list[dict]:
    _need(admin, UserRole.ADMIN)
    out = []
    for v in (await db.scalars(select(Version).order_by(Version.name, Version.version_no))).all():
        n = await db.scalar(select(func.count()).select_from(Member).where(Member.version_id == v.id))
        out.append({"id": str(v.id), "name": v.name, "version_no": v.version_no, "status": v.status, "label_kind": v.label_kind, "members": n, "content_sha256": v.content_sha256, "seed": v.seed})
    return out


# ------------------------------------------------------------------ governance (Admin): human vs scripted, progress, agreement, readiness, audit
async def attest_annotator(db: AsyncSession, admin: User, user_id: uuid.UUID, kind: str, note: str) -> dict:
    _need(admin, UserRole.ADMIN)
    if kind not in ("human_teacher", "human_admin", "scripted_demo", "rejected"):
        raise DomainError("bad_kind", "kind must be human_teacher, human_admin, scripted_demo or rejected")
    if not (note or "").strip():
        raise DomainError("note_required", "an attestation needs a note (who verified the person, how)")
    if user_id == admin.id:
        raise DomainError("self_attestation", "nobody attests themselves")
    target = await db.get(User, user_id)
    if target is None:
        raise DomainError("not_found", "not found")
    db.add(Registry(user_id=user_id, kind=kind, declared_by=admin.id, note=note.strip()))
    _audit(db, admin, "annotator_rejected" if kind == "rejected" else "annotator_attested", detail={"user_id": str(user_id), "kind": kind})
    await db.commit()
    return {"user_id": str(user_id), "kind": kind}


async def teachers(db: AsyncSession, admin: User) -> list[dict]:
    """EVERY active teacher account with the verification state an Admin needs to act on it (so a teacher who has never labelled anything can still be found and verified or
    rejected). The state is the latest Admin attestation; nobody is verified by default. Read-only; no score or audio is returned."""
    _need(admin, UserRole.ADMIN)
    kinds = await annotator_kinds(db)
    acked = {r for (r,) in (await db.execute(select(GuideAck.user_id).where(GuideAck.guide_version == GUIDE_VERSION).distinct())).all()}
    last: dict[str, Registry] = {}
    for r in (await db.scalars(select(Registry).order_by(Registry.declared_at, Registry.id))).all():
        last[str(r.user_id)] = r
    label_counts = {str(u): n for u, n in (await db.execute(select(Ann.annotator_user_id, func.count()).group_by(Ann.annotator_user_id))).all()}
    assigned = await _active_assignments(db)
    open_assigned: dict[str, int] = {}
    for _item, tids in assigned.items():
        for t in tids:
            open_assigned[t] = open_assigned.get(t, 0) + 1
    out = []
    for u in (await db.scalars(select(User).where(User.role == UserRole.TEACHER).order_by(User.created_at, User.id))).all():
        uid = str(u.id)
        d = last.get(uid)
        out.append({
            "user_id": uid, "email": u.email, "full_name": u.full_name, "active": bool(u.is_active),
            "state": kinds.get(uid, "unregistered"),
            "guide_acknowledged": u.id in acked,
            "labels": label_counts.get(uid, 0), "assigned_items": open_assigned.get(uid, 0),
            "last_decision": ({"kind": d.kind, "at": d.declared_at.isoformat(), "by": str(d.declared_by), "note": d.note} if d else None),
        })
    return out


async def annotator_history(db: AsyncSession, admin: User, user_id: uuid.UUID) -> list[dict]:
    """The full append-only decision history for one account, newest first."""
    _need(admin, UserRole.ADMIN)
    if await db.get(User, user_id) is None:
        raise DomainError("not_found", "not found")
    rows = (await db.scalars(select(Registry).where(Registry.user_id == user_id).order_by(Registry.declared_at.desc(), Registry.id.desc()))).all()
    return [{"kind": r.kind, "at": r.declared_at.isoformat(), "by": str(r.declared_by), "note": r.note} for r in rows]


async def annotators(db: AsyncSession, admin: User) -> list[dict]:
    _need(admin, UserRole.ADMIN)
    kinds = await annotator_kinds(db)
    ids = {a.annotator_user_id for a in (await db.scalars(select(Ann))).all()} | {uuid.UUID(k) for k in kinds}
    out = []
    for uid in sorted(ids, key=str):
        u = await db.get(User, uid)
        n = await db.scalar(select(func.count()).select_from(Ann).where(Ann.annotator_user_id == uid))
        out.append({"user_id": str(uid), "role": u.role.value if u else None, "annotations": n, "kind": kinds.get(str(uid), "unregistered")})
    return out


async def audit_log(db: AsyncSession, admin: User, limit: int = 100) -> list[dict]:
    _need(admin, UserRole.ADMIN)
    rows = (await db.scalars(select(Audit).order_by(Audit.at.desc(), Audit.id).limit(min(max(limit, 1), 500)))).all()
    return [{"at": r.at.isoformat(), "actor": str(r.actor_user_id), "role": r.actor_role, "action": r.action, "item_id": str(r.item_id) if r.item_id else None,
             "version_id": str(r.version_id) if r.version_id else None, "detail": r.detail} for r in rows]


def _pairs_agreement(pairs: list[tuple[dict[str, float], dict[str, float]]]) -> dict:
    if not pairs:
        return {"pairs": 0, "mean_abs_diff": None, "needs_adjudication": 0, "needs_adjudication_rate": None}
    mad = {d: round(sum(abs(f[d] - s[d]) for f, s in pairs) / len(pairs), 3) for d in gl.DIMENSIONS}
    total = round(sum(abs(sum(f.values()) - sum(s.values())) for f, s in pairs) / len(pairs), 3)
    need = sum(1 for f, s in pairs if gl.disagreement(f, s)["needs_adjudication"])
    return {"pairs": len(pairs), "mean_abs_diff": mad, "mean_abs_diff_total_of_100": total, "needs_adjudication": need, "needs_adjudication_rate": round(need / len(pairs), 3)}


async def progress(db: AsyncSession, admin: User) -> dict:
    """Labelling progress for the RESEARCH items (workflow-demo items are reported separately and never counted). Agreement is computed on genuinely
    human-attested pairs only; with no such pair the numbers are None (never invented)."""
    _need(admin, UserRole.ADMIN)
    kinds = await annotator_kinds(db)
    items = (await db.scalars(select(Item).order_by(Item.created_at, Item.id))).all()
    research = [i for i in items if i.usage_restriction == "research"]
    demo = [i for i in items if i.usage_restriction != "research"]
    status: dict[str, int] = {}
    human_pairs: list = []
    all_pairs: list = []
    adjudicated_human = 0
    for it in research:
        anns = await _annotations(db, it.id)
        st = await item_status(db, it)
        status[st] = status.get(st, 0) + 1
        f = [a for a in anns if a.round == "first"]
        sc = [a for a in anns if a.round == "second"]
        if f and sc:
            pair = (_scores(f[-1]), _scores(sc[-1]))
            all_pairs.append(pair)
            if all(kinds.get(str(a.annotator_user_id)) in HUMAN_KINDS for a in (f[-1], sc[-1])):
                human_pairs.append(pair)
                adjudicated_human += any(a.round == "adjudication" for a in anns)
    demo_status: dict[str, int] = {}
    for it in demo:
        st = await item_status(db, it)
        demo_status[st] = demo_status.get(st, 0) + 1
    agg_h = _pairs_agreement(human_pairs)
    agg_h["adjudications_recorded"] = adjudicated_human
    agg_h["adjudication_rate_of_pairs"] = round(adjudicated_human / len(human_pairs), 3) if human_pairs else None
    return {"research_items": len(research), "research_status": status, "workflow_demo_items": len(demo), "workflow_demo_status": demo_status,
            "human_agreement": agg_h, "all_accounts_agreement_includes_scripted": _pairs_agreement(all_pairs),
            "annotator_kinds": {k: sum(1 for v in kinds.values() if v == k) for k in ("human_teacher", "human_admin", "scripted_demo")},
            "note": "synthetic research data; scripted demo labels are never counted as human evidence"}


async def readiness(db: AsyncSession, admin: User) -> dict:
    """Is there enough genuinely human-labelled, Admin-approved, non-demo synthetic data for an EXPERIMENT (not for any quality claim)? Targets: gold_labels.TARGETS (owner decision O-11)."""
    _need(admin, UserRole.ADMIN)
    kinds = await annotator_kinds(db)
    eligible: list[Item] = []
    for it in (await db.scalars(select(Item).where(Item.approved_at.is_not(None), Item.usage_restriction == "research"))).all():
        anns = await _annotations(db, it.id)
        if anns and all(kinds.get(str(a.annotator_user_id)) in HUMAN_KINDS for a in anns):
            eligible.append(it)
    t = gl.TARGETS
    by_level = {lv: sum(1 for i in eligible if i.cefr_level == lv) for lv in gl.CEFR_LEVELS}
    topics = len({i.topic for i in eligible})
    groups = len({i.script_group for i in eligible})
    reasons = []
    if len(eligible) < t["min_accepted"]:
        reasons.append(f"{len(eligible)} eligible items < {t['min_accepted']} required")
    for lv, n in by_level.items():
        if n < t["min_per_level"]:
            reasons.append(f"{lv}: {n} < {t['min_per_level']}")
    if topics < t["min_topics"]:
        reasons.append(f"{topics} topics < {t['min_topics']}")
    return {"eligible_items": len(eligible), "by_level": by_level, "topics": topics, "script_groups": groups, "targets": t, "ready_for_experiment": not reasons, "blocking_reasons": reasons,
            "note": "even when ready this licenses an experiment on synthetic TTS speech only, never a production-quality claim; an approved experimental protocol is also required"}


# ------------------------------------------------------------------ Teacher readiness (Round 9): status, guide, "cannot assess", assignments, funnel
async def me(db: AsyncSession, teacher: User) -> dict:
    _need(teacher, UserRole.TEACHER)
    kind = (await annotator_kinds(db)).get(str(teacher.id), "unregistered")
    acked = await _acked(db, teacher.id)
    q = await queue(db, teacher)
    mine = await db.scalar(select(func.count(func.distinct(Ann.item_id))).where(Ann.annotator_user_id == teacher.id))
    state = ("ready" if kind == "human_teacher" and acked else "guide_not_acknowledged" if kind == "human_teacher" else "demo_account" if kind == "scripted_demo" else "pending_admin_verification")
    return {"attestation": kind, "state": state, "guide_version": GUIDE_VERSION, "guide_acknowledged": acked, "open_items": len(q), "items_labelled_by_me": mine,
            "message": {"ready": "Bạn có thể gán nhãn các mẫu được giao.", "guide_not_acknowledged": "Hãy đọc và xác nhận hướng dẫn gán nhãn trước khi bắt đầu.",
                        "demo_account": "Tài khoản kịch bản: chỉ dùng để thử quy trình, nhãn không được tính vào bộ dữ liệu thật.",
                        "pending_admin_verification": "Quản trị viên chưa xác nhận bạn là giáo viên thật nên bạn chưa thể gán nhãn các mẫu nghiên cứu."}[state]}


async def acknowledge_guide(db: AsyncSession, teacher: User) -> dict:
    _need(teacher, UserRole.TEACHER)
    if not await _acked(db, teacher.id):
        db.add(GuideAck(user_id=teacher.id, guide_version=GUIDE_VERSION))
        _audit(db, teacher, "guide_acknowledged", detail={"guide_version": GUIDE_VERSION})
        await db.commit()
    return {"guide_version": GUIDE_VERSION, "acknowledged": True}


async def skip_item(db: AsyncSession, teacher: User, item_id: uuid.UUID, reason: str) -> dict:
    """"I cannot assess this reliably" (inaudible audio, outside my competence ...). Never a label; the item leaves this teacher's queue and Admin sees the count."""
    _need(teacher, UserRole.TEACHER)
    if not (reason or "").strip():
        raise DomainError("reason_required", "a reason is required")
    item = await db.get(Item, item_id)
    if item is None:
        raise DomainError("not_found", "not found")
    kind = (await annotator_kinds(db)).get(str(teacher.id), "unregistered")
    if not _may_see(item, teacher, kind, await _active_assignments(db), await _skipped_by(db, teacher.id)):
        raise DomainError("not_found", "not found")
    db.add(Skip(item_id=item_id, teacher_id=teacher.id, reason=reason.strip()))
    _audit(db, teacher, "item_skipped", item_id=item_id, detail={"reason_given": True})
    await db.commit()
    return {"id": str(item_id), "skipped": True}


async def assign(db: AsyncSession, admin: User, item_ids: list[uuid.UUID], teacher_id: uuid.UUID, action: str, note: str | None = None) -> dict:
    _need(admin, UserRole.ADMIN)
    if action not in ("assign", "unassign"):
        raise DomainError("bad_action", "action must be assign or unassign")
    if action == "assign" and (await annotator_kinds(db)).get(str(teacher_id)) != "human_teacher":
        raise DomainError("not_attested_human", "an item can only be assigned to an Admin-attested human teacher")
    done, refused = 0, []
    for iid in item_ids:
        it = await db.get(Item, iid)
        if it is None or it.usage_restriction != "research" or it.approved_at or it.rejected_at:
            refused.append({"id": str(iid), "code": "not_assignable"})
            continue
        db.add(Assignment(item_id=iid, teacher_id=teacher_id, action=action, assigned_by=admin.id, note=note))
        done += 1
    if done:
        _audit(db, admin, "items_assigned" if action == "assign" else "items_unassigned", detail={"teacher_id": str(teacher_id), "count": done})
    await db.commit()
    return {"changed": done, "refused": refused}


async def plan_assignments(db: AsyncSession, admin: User, teacher_ids: list[uuid.UUID], *, apply: bool) -> dict:
    """Round-robin plan: every pending research item (no active assignment yet) gets TWO different attested human teachers (first + second reviewer). A dry run changes nothing."""
    _need(admin, UserRole.ADMIN)
    kinds = await annotator_kinds(db)
    teachers = [t for t in dict.fromkeys(teacher_ids) if kinds.get(str(t)) == "human_teacher"]
    if len(teachers) < 2:
        raise DomainError("need_two_humans", "at least two Admin-attested human teachers are required for independent double review")
    assigned = await _active_assignments(db)
    pending = [i for i in (await db.scalars(select(Item).where(Item.usage_restriction == "research", Item.approved_at.is_(None), Item.rejected_at.is_(None)).order_by(Item.created_at, Item.id))).all()
               if str(i.id) not in assigned and not await _annotations(db, i.id)]
    plan, load = [], {str(t): 0 for t in teachers}
    for k, it in enumerate(pending):
        order = sorted(teachers, key=lambda t: (load[str(t)], str(t)))[:2]
        for t in order:
            load[str(t)] += 1
        plan.append({"item_id": str(it.id), "teachers": [str(t) for t in order]})
    if apply:
        for p in plan:
            for t in p["teachers"]:
                db.add(Assignment(item_id=uuid.UUID(p["item_id"]), teacher_id=uuid.UUID(t), action="assign", assigned_by=admin.id, note="auto plan"))
        _audit(db, admin, "assignment_plan_applied", detail={"items": len(plan), "teachers": len(teachers)})
        await db.commit()
    return {"applied": apply, "items": len(plan), "load": load, "plan": plan[:200]}


async def funnel(db: AsyncSession, admin: User) -> dict:
    """Labelling funnel over RESEARCH items by attested-human labels only (a scripted/unregistered label can never be counted). Counts are exact; agreement is in `progress`."""
    _need(admin, UserRole.ADMIN)
    kinds = await annotator_kinds(db)
    items = (await db.scalars(select(Item).where(Item.usage_restriction == "research"))).all()
    n = {"research_items": len(items), "first_review": 0, "second_review": 0, "disagreement": 0, "adjudicated": 0, "approved": 0, "rejected": 0, "missing_first": 0, "missing_second": 0}
    skips = {str(r[0]): r[1] for r in (await db.execute(select(Skip.item_id, func.count()).group_by(Skip.item_id))).all()}
    for it in items:
        anns = [a for a in await _annotations(db, it.id) if kinds.get(str(a.annotator_user_id)) in HUMAN_KINDS]
        f = [a for a in anns if a.round == "first"]
        sc = [a for a in anns if a.round == "second"]
        n["first_review"] += bool(f)
        n["second_review"] += bool(sc)
        n["missing_first"] += not f and not it.rejected_at
        n["missing_second"] += bool(f) and not sc and not it.rejected_at
        if f and sc and gl.disagreement(_scores(f[-1]), _scores(sc[-1]))["needs_adjudication"]:
            n["disagreement"] += 1
            n["adjudicated"] += any(a.round == "adjudication" for a in anns)
        n["approved"] += bool(it.approved_at)
        n["rejected"] += bool(it.rejected_at)
    n["items_with_cannot_assess"] = len(skips)
    n["items_flagged_by_two_or_more_teachers"] = sum(1 for v in skips.values() if v >= 2)
    n["inter_rater_agreement"] = "insufficient_data" if n["second_review"] == 0 else "see progress.human_agreement"
    return n
