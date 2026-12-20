"""Versioned, validated, split and locked TEXT datasets for the speaking-rubric scorer (Day 2).

Reuses: `evaluation.rubric` (dimension names, weights, 0.5 step), `model_registry.lifecycle.canonical_sha256`,
`training_data.domain._unit_interval` (deterministic group hash). Lifecycle: draft -> validated -> locked.

Policy (owner decision D1): silver labels are pseudo-labels produced by the baseline model; they may be used
for train/val only. Gold (teacher-reviewed) labels are reserved for the held-out test split and are never used
for training, prompt tuning or model selection. The DB also enforces this (CHECK constraints)."""
import hashlib
import re
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_training import AiDataset, AiDatasetItem, AiDatasetVersion
from app.services.ai.model_registry.lifecycle import canonical_sha256
from app.services.evaluation.rubric import RubricError, validate_scores
from app.services.training_data.domain import _unit_interval

MIN_WORDS, MAX_WORDS = 5, 400
MAX_TOPIC_CHARS = 300
LABEL_KINDS = ("silver", "gold")
DEFAULT_RATIOS = {"train": 0.8, "val": 0.1, "test": 0.1}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d\s().-]{8,}\d)(?!\d)")


class DatasetError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def validate_record(rec: dict[str, Any]) -> list[str]:
    """Returns the list of rejection reasons (empty = valid). Never mutates, never silently repairs."""
    reasons: list[str] = []
    topic, tr = rec.get("topic"), rec.get("transcript")
    if not isinstance(topic, str) or not topic.strip():
        reasons.append("missing_topic")
    elif len(topic) > MAX_TOPIC_CHARS:
        reasons.append("topic_too_long")
    if not isinstance(tr, str) or not tr.strip():
        reasons.append("missing_transcript")
    else:
        words = tr.split()
        if len(words) < MIN_WORDS:
            reasons.append("transcript_too_short")
        if len(words) > MAX_WORDS:
            reasons.append("transcript_too_long")
        letters = sum(c.isalpha() for c in tr)
        latin = sum(c.isascii() and c.isalpha() for c in tr)
        if letters == 0 or latin / letters < 0.9:
            reasons.append("unsupported_language_not_english")
        if "\x00" in tr or "\x00" in (topic or ""):
            reasons.append("control_characters")
        if _EMAIL.search(tr) or _PHONE.search(tr):
            reasons.append("possible_personal_data")
    if not rec.get("source_group"):
        reasons.append("missing_source_group")
    kind = rec.get("label_kind")
    if kind not in LABEL_KINDS:
        reasons.append("invalid_label_kind")
    if not rec.get("label_source"):
        reasons.append("missing_label_source")
    label = rec.get("label")
    if not isinstance(label, dict):
        reasons.append("missing_label")
    else:
        try:
            validate_scores(scores_of(label))
        except RubricError as exc:
            reasons.append(f"invalid_label: {exc}")
    return reasons


def scores_of(label: dict[str, Any]) -> dict[str, Any]:
    """The rubric dimensions of a label; `overall` is derived and `target` is the full teacher output used as the
    supervised text target (distillation) - neither is a score."""
    return {k: v for k, v in label.items() if k not in ("overall", "target")}


def item_sha256(rec: dict[str, Any]) -> str:
    return canonical_sha256({"topic": rec["topic"].strip(), "transcript": normalise(rec["transcript"])})


async def create_dataset(db: AsyncSession, *, name: str, kind: str, created_by: uuid.UUID | None = None,
                         description: str | None = None) -> AiDataset:
    ds = AiDataset(name=name, task="speaking_rubric_scoring", kind=kind, description=description, created_by=created_by)
    db.add(ds)
    await db.flush()
    return ds


async def create_version(db: AsyncSession, *, dataset_id: uuid.UUID, created_by: uuid.UUID | None = None) -> AiDatasetVersion:
    n = (await db.scalar(select(func.coalesce(func.max(AiDatasetVersion.version_no), 0)).where(AiDatasetVersion.dataset_id == dataset_id))) + 1
    v = AiDatasetVersion(dataset_id=dataset_id, version_no=n, status="draft", created_by=created_by)
    db.add(v)
    await db.flush()
    return v


async def ingest(db: AsyncSession, *, version_id: uuid.UUID, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Validates every record; valid ones become items of the DRAFT version, invalid/duplicate ones are
    rejected with reasons and reported (never silently dropped, never silently included)."""
    version = await db.scalar(select(AiDatasetVersion).where(AiDatasetVersion.id == version_id).with_for_update())
    if version is None or version.status != "draft":
        raise DatasetError("version_not_draft", "records can only be ingested into a draft version")
    seen = set((await db.scalars(select(AiDatasetItem.item_sha256).where(AiDatasetItem.version_id == version_id))).all())
    accepted, rejected = 0, []
    for i, rec in enumerate(records):
        reasons = validate_record(rec)
        sha = None
        if not reasons:
            sha = item_sha256(rec)
            if sha in seen:
                reasons.append("duplicate_of_existing_item")
        if reasons:
            rejected.append({"index": i, "source_group": rec.get("source_group"), "reasons": reasons})
            continue
        seen.add(sha)
        label = {k: float(v) for k, v in scores_of(rec["label"]).items()}
        if isinstance(rec["label"].get("target"), dict):
            label["target"] = rec["label"]["target"]
        db.add(AiDatasetItem(
            version_id=version_id, source_group=rec["source_group"], topic=rec["topic"].strip(), transcript=rec["transcript"].strip(),
            level_hint=rec.get("level_hint"), label=label, label_kind=rec["label_kind"], label_source=rec["label_source"],
            synthetic=bool(rec.get("synthetic", True)), item_sha256=sha))
        accepted += 1
    await db.flush()
    reasons_count = Counter(r for rej in rejected for r in (x.split(":")[0] for x in rej["reasons"]))
    return {"submitted": len(records), "accepted": accepted, "rejected": len(rejected),
            "rejected_by_reason": dict(reasons_count), "rejected_records": rejected}


async def validate_version(db: AsyncSession, *, version_id: uuid.UUID) -> dict[str, Any]:
    """Re-validates the stored items (defence in depth) and moves draft -> validated only if clean."""
    version = await db.scalar(select(AiDatasetVersion).where(AiDatasetVersion.id == version_id).with_for_update())
    if version is None or version.status != "draft":
        raise DatasetError("version_not_draft", "only a draft version can be validated")
    items = (await db.scalars(select(AiDatasetItem).where(AiDatasetItem.version_id == version_id))).all()
    problems = []
    for it in items:
        r = validate_record({"topic": it.topic, "transcript": it.transcript, "source_group": it.source_group,
                             "label_kind": it.label_kind, "label_source": it.label_source, "label": it.label})
        if r:
            problems.append({"item_id": str(it.id), "reasons": r})
    kinds = Counter(i.label_kind for i in items)
    if not items:
        problems.append({"item_id": None, "reasons": ["empty_version"]})
    report = {"items": len(items), "label_kinds": dict(kinds), "problems": problems, "ok": not problems}
    version.validation = report
    if report["ok"]:
        version.status = "validated"
        version.validated_at = datetime.now(UTC)
    await db.flush()
    return report


def assign_split(group: str, *, seed: int, kind: str, ratios: dict[str, float]) -> str:
    """Deterministic and GROUP-SAFE. Gold -> 'test' always; silver -> train/val only (ratios renormalised)."""
    if kind == "gold":
        return "test"
    tr, va = ratios["train"], ratios["val"]
    return "train" if _unit_interval(seed, group) < tr / (tr + va) else "val"


async def lock_version(db: AsyncSession, *, version_id: uuid.UUID, seed: int, ratios: dict[str, float] | None = None) -> AiDatasetVersion:
    ratios = ratios or DEFAULT_RATIOS
    if abs(sum(ratios.values()) - 1.0) > 1e-9 or set(ratios) != {"train", "val", "test"}:
        raise DatasetError("bad_ratios", "ratios must be train/val/test and sum to 1")
    version = await db.scalar(select(AiDatasetVersion).where(AiDatasetVersion.id == version_id).with_for_update())
    if version is None or version.status != "validated":
        raise DatasetError("version_not_validated", "only a validated version can be locked")
    items = (await db.scalars(select(AiDatasetItem).where(AiDatasetItem.version_id == version_id))).all()
    # a source group must not carry both kinds (it would straddle test and train)
    kinds_by_group: dict[str, set[str]] = {}
    for it in items:
        kinds_by_group.setdefault(it.source_group, set()).add(it.label_kind)
    mixed = sorted(g for g, k in kinds_by_group.items() if len(k) > 1)
    if mixed:
        raise DatasetError("group_mixes_label_kinds", f"source groups with both silver and gold items: {mixed[:5]}")
    for it in items:
        it.split = assign_split(it.source_group, seed=seed, kind=it.label_kind, ratios=ratios)
    await db.flush()
    counts: dict[str, int] = Counter(i.split for i in items)  # type: ignore[assignment]
    if counts.get("train", 0) == 0 or counts.get("val", 0) == 0:
        raise DatasetError("insufficient_data", f"train/val would be empty: {dict(counts)}; add data or change seed/ratios")
    # train must not share a transcript or a group with val/test (leakage guard; groups are split-pure by construction)
    by_group: dict[str, set[str]] = {}
    for it in items:
        by_group.setdefault(it.source_group, set()).add(it.split or "")
    leaking = [g for g, s in by_group.items() if len(s) > 1]
    if leaking:  # pragma: no cover - defensive
        raise DatasetError("group_leakage", f"groups across splits: {leaking[:5]}")
    entries = [{"sha": i.item_sha256, "split": i.split, "kind": i.label_kind, "label": i.label, "group": i.source_group}
               for i in sorted(items, key=lambda x: x.item_sha256)]
    manifest = {
        "task": "speaking_rubric_scoring", "seed": seed, "ratios": ratios, "rubric": "speaking_eval_v1",
        "splits": dict(counts),
        "by_split_and_kind": {f"{s}/{k}": c for (s, k), c in sorted(Counter((i.split, i.label_kind) for i in items).items())},
        "groups": len(by_group), "synthetic_items": sum(1 for i in items if i.synthetic),
        "label_sources": sorted({i.label_source for i in items}),
        "label_note": "silver = pseudo-labels from the baseline model (train/val only); gold = teacher-reviewed (test only)",
    }
    declared = (version.manifest or {}).get("declaration")   # Master 4: the declaration made in the Admin AI Center survives the lock (it is not part of content_sha256)
    if declared:
        manifest["declaration"] = declared
    version.seed, version.split_ratios, version.item_count = seed, ratios, len(items)
    version.manifest = manifest
    version.content_sha256 = canonical_sha256({"manifest": {k: manifest[k] for k in ("task", "seed", "ratios", "rubric")}, "items": entries})
    version.status = "locked"
    version.locked_at = datetime.now(UTC)
    await db.flush()
    return version


async def verify_version(db: AsyncSession, *, version_id: uuid.UUID) -> bool:
    """Recomputes the content hash from the stored rows (used before every training/evaluation: D-5 spirit)."""
    version = await db.get(AiDatasetVersion, version_id)
    if version is None or version.status != "locked":
        return False
    items = (await db.scalars(select(AiDatasetItem).where(AiDatasetItem.version_id == version_id))).all()
    entries = [{"sha": i.item_sha256, "split": i.split, "kind": i.label_kind, "label": i.label, "group": i.source_group}
               for i in sorted(items, key=lambda x: x.item_sha256)]
    m = version.manifest or {}
    again = canonical_sha256({"manifest": {k: m.get(k) for k in ("task", "seed", "ratios", "rubric")}, "items": entries})
    return again == version.content_sha256 and len(items) == version.item_count


async def export_split(db: AsyncSession, *, version_id: uuid.UUID, split: str) -> list[dict[str, Any]]:
    """Rows of one split of a LOCKED version, ordered deterministically (what the trainer/evaluator reads)."""
    version = await db.get(AiDatasetVersion, version_id)
    if version is None or version.status != "locked":
        raise DatasetError("version_not_locked", "only locked versions can be exported")
    rows = (await db.scalars(select(AiDatasetItem).where(AiDatasetItem.version_id == version_id, AiDatasetItem.split == split)
                             .order_by(AiDatasetItem.item_sha256))).all()
    return [{"id": str(r.id), "topic": r.topic, "transcript": r.transcript, "label": r.label, "label_kind": r.label_kind,
             "source_group": r.source_group, "item_sha256": r.item_sha256} for r in rows]


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
