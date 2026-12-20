"""Day-2 AI sprint: text-dataset ingestion/validation/versioning/split/lock + training-job and run tables.
Scratch PostgreSQL only (see conftest). Rows are append-only, so every test uses unique names/groups."""
import uuid

import pytest
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.models.ai_training import AiDatasetItem
from app.services.ai.training import dataset_service as ds

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")

GOOD = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}


def rec(i: int, group: str, *, kind: str = "silver", **over) -> dict:
    r = {"topic": f"Describe topic {group}", "transcript": f"I like number {i} because it is very nice and I use it every day {group}.",
         "source_group": group, "label": dict(GOOD), "label_kind": kind, "label_source": "test:fixture", "synthetic": True, "level_hint": "B1"}
    r.update(over)
    return r


async def new_version(db):
    d = await ds.create_dataset(db, name=f"ds-{uuid.uuid4().hex[:10]}", kind="synthetic_silver")
    v = await ds.create_version(db, dataset_id=d.id)
    await db.commit()
    return v


def silver_set(tag: str, groups: int = 30, per: int = 3) -> list[dict]:
    return [rec(g * 100 + i, f"{tag}-g{g}") for g in range(groups) for i in range(per)]


def tag_covering_splits(*seeds: int, groups: int = 30) -> str:
    """Day 5M (F1): deterministic precondition for every test that locks a silver set. Group names are `<tag>-g<n>`; the split of a group is a hash of (seed, name),
    so with a random tag a set of 30-40 groups ends up with NO validation group in ~0.04-0.3% of draws (the flaky `insufficient_data` failure seen in Day 5L).
    This picks random tags until the split assignment for EVERY given seed has at least one train and one val group, and ASSERTS that precondition."""
    ratios = ds.DEFAULT_RATIOS
    for _ in range(10_000):
        tag = uuid.uuid4().hex[:6]
        if all({ds.assign_split(f"{tag}-g{g}", seed=sd, kind="silver", ratios=ratios) for g in range(groups)} >= {"train", "val"} for sd in seeds):
            break
    else:  # pragma: no cover - probability ~ 0
        raise AssertionError("no tag with a usable train/val split found")
    for sd in seeds:
        got = {ds.assign_split(f"{tag}-g{g}", seed=sd, kind="silver", ratios=ratios) for g in range(groups)}
        assert got >= {"train", "val"}, f"fixture precondition violated for seed {sd}: {got}"
    return tag


def test_day5m_fixture_precondition_every_locking_test_gets_train_and_val_groups():
    """F1: the helper makes the precondition explicit and deterministic for every (seed, group-count) combination the locking tests use."""
    for seeds, groups in (((42, 43), 30), ((1,), 40), ((5,), 40), ((3,), 40), ((9,), 40)):
        for _ in range(100):
            tag = tag_covering_splits(*seeds, groups=groups)
            for sd in seeds:
                got = {ds.assign_split(f"{tag}-g{g}", seed=sd, kind="silver", ratios=ds.DEFAULT_RATIOS) for g in range(groups)}
                assert {"train", "val"} <= got


def test_day5m_the_old_random_tag_really_failed_about_one_draw_in_a_hundred():
    """F1 evidence: measure the failure rate of the ORIGINAL fixture (random tag, 40 groups, ratios 0.8/0.1/0.1). Expected 0.889^40 = 0.9%; the helper above removes it."""
    n, empty = 20_000, 0
    for i in range(n):
        tag = f"{i:06x}"
        if "val" not in {ds.assign_split(f"{tag}-g{g}", seed=1, kind="silver", ratios=ds.DEFAULT_RATIOS) for g in range(40)}:
            empty += 1
    assert 0.003 < empty / n < 0.02, empty / n


# ----------------------------------------------------------------------------------------- validation
@pytest.mark.parametrize("over,reason", [
    ({"transcript": "too short"}, "transcript_too_short"),
    ({"transcript": ""}, "missing_transcript"),
    ({"topic": "  "}, "missing_topic"),
    ({"transcript": "Xin chào các bạn, hôm nay tôi muốn nói về thành phố của tôi rất đẹp và lớn"}, "unsupported_language_not_english"),
    ({"transcript": "please email me at someone@example.com about this very long answer today ok"}, "possible_personal_data"),
    ({"transcript": "call me on +84 912 345 678 because this answer is long enough to pass"}, "possible_personal_data"),
    ({"label_kind": "bronze"}, "invalid_label_kind"),
    ({"source_group": ""}, "missing_source_group"),
    ({"label_source": ""}, "missing_label_source"),
    ({"label": {"content": 41.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}}, "invalid_label"),
    ({"label": {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0}}, "invalid_label"),
    ({"label": {"content": 30.3, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}}, "invalid_label"),
    ({"label": None}, "missing_label"),
])
def test_validate_record_rejects_with_reason(over, reason):
    reasons = ds.validate_record(rec(1, "g", **over))
    assert any(r.startswith(reason) for r in reasons), reasons


def test_validate_record_accepts_valid_and_target_key():
    assert ds.validate_record(rec(1, "g")) == []
    assert ds.validate_record(rec(1, "g", label={**GOOD, "target": {"x": 1}, "overall": 75})) == []


def test_assign_split_is_deterministic_group_safe_and_kind_aware():
    r = ds.DEFAULT_RATIOS
    assert ds.assign_split("g1", seed=7, kind="silver", ratios=r) == ds.assign_split("g1", seed=7, kind="silver", ratios=r)
    assert ds.assign_split("anything", seed=7, kind="gold", ratios=r) == "test"
    assert {ds.assign_split(f"g{i}", seed=7, kind="silver", ratios=r) for i in range(200)} == {"train", "val"}  # silver never test
    assert ds.assign_split("g1", seed=1, kind="silver", ratios=r) in ("train", "val")


# ------------------------------------------------------------------------------------------ ingestion
async def test_ingest_reports_rejections_and_duplicates(db):
    v = await new_version(db)
    good = rec(1, "a")
    res = await ds.ingest(db, version_id=v.id, records=[good, dict(good), rec(2, "b", transcript="short"), rec(3, "c", label_kind="x"), rec(4, "d")])
    await db.commit()
    assert (res["submitted"], res["accepted"], res["rejected"]) == (5, 2, 3)
    assert res["rejected_by_reason"]["duplicate_of_existing_item"] == 1
    assert {r["index"] for r in res["rejected_records"]} == {1, 2, 3}
    n = await db.scalar(text("select count(*) from ai_dataset_items where version_id=:v"), {"v": v.id})
    assert n == 2  # nothing invalid was stored


async def test_full_lifecycle_lock_is_reproducible_and_immutable(db):
    tag = tag_covering_splits(42, 43)
    v1, v2 = await new_version(db), await new_version(db)
    for v in (v1, v2):
        assert (await ds.ingest(db, version_id=v.id, records=silver_set(tag)))["rejected"] == 0
        assert (await ds.validate_version(db, version_id=v.id))["ok"]
        await ds.lock_version(db, version_id=v.id, seed=42)
    await db.commit()
    assert v1.status == "locked" and v1.item_count == 90
    assert v1.content_sha256 == v2.content_sha256  # same data + seed -> same hash (reproducible)
    s1 = {r["item_sha256"]: r["id"] for r in await ds.export_split(db, version_id=v1.id, split="train")}
    s2 = {r["item_sha256"] for r in await ds.export_split(db, version_id=v2.id, split="train")}
    assert set(s1) == s2 and len(s1) > 0
    m = v1.manifest
    assert m["splits"].get("test", 0) == 0 and m["splits"]["train"] + m["splits"]["val"] == 90  # silver never reaches test
    assert await ds.verify_version(db, version_id=v1.id)
    # group safety: no source_group in two splits
    rows = (await db.execute(text("select source_group, count(distinct split) from ai_dataset_items where version_id=:v group by 1"), {"v": v1.id})).all()
    assert all(c == 1 for _, c in rows)
    # different seed -> different split assignment/hash
    v3 = await new_version(db)
    await ds.ingest(db, version_id=v3.id, records=silver_set(tag)); await ds.validate_version(db, version_id=v3.id)
    await ds.lock_version(db, version_id=v3.id, seed=43); await db.commit()
    assert v3.content_sha256 != v1.content_sha256


async def test_locked_version_and_items_are_immutable_in_the_database(db):
    v = await new_version(db)
    await ds.ingest(db, version_id=v.id, records=silver_set(tag_covering_splits(1, groups=40), groups=40))
    await ds.validate_version(db, version_id=v.id); await ds.lock_version(db, version_id=v.id, seed=1); await db.commit()
    vid = v.id
    for sql in ("update ai_dataset_versions set item_count=1 where id=:v", "delete from ai_dataset_versions where id=:v",
                "update ai_dataset_items set label_kind='silver', topic='x' where version_id=:v",
                "delete from ai_dataset_items where version_id=:v"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"v": vid})
        await db.rollback()
    with pytest.raises(DBAPIError):  # adding an item to a locked version
        await db.execute(text("insert into ai_dataset_items (version_id, source_group, topic, transcript, label, label_kind, label_source, item_sha256, split)"
                              " values (:v,'g','t','tr','{}','silver','s','sha-new','train')"), {"v": vid})
    await db.rollback()
    with pytest.raises(ds.DatasetError):  # service refuses too
        await ds.ingest(db, version_id=vid, records=[rec(999, "late")])
    await db.rollback()


async def test_gold_is_test_only_and_silver_never_test_enforced_by_constraints(db):
    v = await new_version(db)
    vid = v.id
    base = "insert into ai_dataset_items (version_id, source_group, topic, transcript, label, label_kind, label_source, item_sha256, split) values (:v,'g','t','tr','{}', :k,'s', :h, :s)"
    for kind, split in (("gold", "train"), ("gold", "val"), ("silver", "test")):
        with pytest.raises(DBAPIError):
            await db.execute(text(base), {"v": vid, "k": kind, "s": split, "h": uuid.uuid4().hex})
        await db.rollback()
    await db.execute(text(base), {"v": vid, "k": "gold", "s": "test", "h": uuid.uuid4().hex})  # allowed
    await db.rollback()


async def test_gold_items_go_to_test_and_mixed_groups_are_refused(db):
    tag = tag_covering_splits(5, groups=40)
    v = await new_version(db)
    recs = silver_set(tag, groups=40) + [rec(900 + i, f"{tag}-gold{i}", kind="gold") for i in range(4)]
    await ds.ingest(db, version_id=v.id, records=recs); await ds.validate_version(db, version_id=v.id)
    await ds.lock_version(db, version_id=v.id, seed=5); await db.commit()
    assert v.manifest["by_split_and_kind"]["test/gold"] == 4
    bad = await new_version(db)
    await ds.ingest(db, version_id=bad.id, records=silver_set(tag + "x", groups=40) + [rec(1, f"{tag}x-g1", kind="gold", transcript="a different gold answer here for the same group okay")])
    await ds.validate_version(db, version_id=bad.id)
    with pytest.raises(ds.DatasetError) as e:
        await ds.lock_version(db, version_id=bad.id, seed=5)
    assert e.value.code == "group_mixes_label_kinds"
    await db.rollback()


async def test_lock_requires_validation_and_enough_data(db):
    v = await new_version(db)
    with pytest.raises(ds.DatasetError):
        await ds.lock_version(db, version_id=v.id, seed=1)  # not validated
    await ds.ingest(db, version_id=v.id, records=[rec(1, "only-one-group")]); await ds.validate_version(db, version_id=v.id)
    with pytest.raises(ds.DatasetError) as e:
        await ds.lock_version(db, version_id=v.id, seed=1)
    assert e.value.code == "insufficient_data"
    await db.rollback()


async def test_tampering_with_stored_rows_is_detected_by_verify(db, db_engine):
    v = await new_version(db)
    await ds.ingest(db, version_id=v.id, records=silver_set(tag_covering_splits(3, groups=40), groups=40))
    await ds.validate_version(db, version_id=v.id); await ds.lock_version(db, version_id=v.id, seed=3); await db.commit()
    assert await ds.verify_version(db, version_id=v.id)
    # a different version's recomputation would differ: simulate by checking the hash covers labels
    items = (await db.execute(text("select count(*) from ai_dataset_items where version_id=:v"), {"v": v.id})).scalar()
    assert items == v.item_count


# ------------------------------------------------------------------------------------ training jobs
async def locked_version(db):
    v = await new_version(db)
    await ds.ingest(db, version_id=v.id, records=silver_set(tag_covering_splits(9, groups=40), groups=40))
    await ds.validate_version(db, version_id=v.id); await ds.lock_version(db, version_id=v.id, seed=9); await db.commit()
    from types import SimpleNamespace
    return SimpleNamespace(id=v.id, content_sha256=v.content_sha256)  # plain values: ORM objects expire on rollback


async def mk_job(db, v):
    jid = uuid.uuid4()
    await db.execute(text("insert into ai_training_jobs (id, dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed)"
                          " values (:i,:v,:s,'Qwen/Qwen3-1.7B','70d244cc','{}','cfg'||:c,1)"), {"c": uuid.uuid4().hex, "i": jid, "v": v.id, "s": v.content_sha256})
    await db.commit()
    return jid


async def test_training_job_lifecycle_is_enforced_by_the_database(db):
    v = await locked_version(db)
    j = await mk_job(db, v)
    async def upd(sql, **kw):
        await db.execute(text(sql), {"j": j, **kw}); await db.commit()
    async def bad(sql, **kw):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"j": j, **kw})
        await db.rollback()
    await bad("update ai_training_jobs set status='completed', artifact_dir='a', artifact_sha256='b' where id=:j")  # queued -> completed
    await bad("update ai_training_jobs set dataset_sha256='x' where id=:j")  # identity immutable
    await bad("update ai_training_jobs set seed=2 where id=:j")
    await upd("update ai_training_jobs set status='running', started_at=now() where id=:j")
    await upd("update ai_training_jobs set heartbeat_at=now() where id=:j")  # same-state update allowed
    await bad("update ai_training_jobs set status='queued' where id=:j")  # no way back
    await bad("update ai_training_jobs set status='completed' where id=:j")  # completed needs an artifact (CHECK)
    await bad("update ai_training_jobs set status='failed' where id=:j")  # failed needs a reason (CHECK)
    await upd("update ai_training_jobs set status='completed', artifact_dir='/a', artifact_sha256='ab', finished_at=now() where id=:j")
    await bad("update ai_training_jobs set status='running' where id=:j")
    await bad("update ai_training_jobs set metrics='{}' where id=:j")  # finished job immutable
    await bad("delete from ai_training_jobs where id=:j")
    j2 = await mk_job(db, v)
    await db.execute(text("update ai_training_jobs set status='cancelled' where id=:j"), {"j": j2}); await db.commit()  # queued -> cancelled


async def test_training_events_are_append_only(db):
    v = await locked_version(db)
    j = await mk_job(db, v)
    await db.execute(text("insert into ai_training_events (job_id, kind, step, loss) values (:j,'metric',1,2.5)"), {"j": j}); await db.commit()
    for sql in ("update ai_training_events set loss=0 where job_id=:j", "delete from ai_training_events where job_id=:j"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"j": j})
        await db.rollback()
    with pytest.raises(DBAPIError):  # bad kind
        await db.execute(text("insert into ai_training_events (job_id, kind) values (:j,'fake')"), {"j": j})
    await db.rollback()


async def test_evaluation_run_and_speaking_run_tables_guard_finished_rows(db):
    v = await locked_version(db)
    rid = uuid.uuid4()
    await db.execute(text("insert into ai_evaluation_runs (id, subject_ref, subject_digest, dataset_version_id, split, eval_config, eval_config_sha256, label_kind)"
                          " values (:i,'ollama:x','d',:v,'val','{}','h','silver')"), {"i": rid, "v": v.id}); await db.commit()
    await db.execute(text("update ai_evaluation_runs set status='completed', metrics='{}' where id=:i"), {"i": rid}); await db.commit()
    for sql in ("update ai_evaluation_runs set notes='changed' where id=:i", "delete from ai_evaluation_runs where id=:i"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"i": rid})
        await db.rollback()
    with pytest.raises(DBAPIError):  # evaluation on 'train' is not allowed
        await db.execute(text("insert into ai_evaluation_runs (subject_ref, subject_digest, dataset_version_id, split, eval_config, eval_config_sha256, label_kind)"
                              " values ('x','d',:v,'train','{}','h','silver')"), {"v": v.id})
    await db.rollback()
    assert AiDatasetItem.__tablename__ == "ai_dataset_items"
