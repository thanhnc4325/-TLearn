"""READ-ONLY integration test of the registry runtime loader against the isolated scratch cluster (schema at k2, synthetic data).
Skipped unless TLEARN_SCRATCH_DB_TEST=1 and DATABASE_URL names a scratch database (conftest guard). Issues SELECTs only and rolls back."""
import os

import pytest
from sqlalchemy import text

from app.db.session import AsyncSessionLocal
from app.models.enums import AiTask
from app.services.ai.model_registry import runtime as rt
from app.services.ai.model_selection import Audience, SelectionError, build_options, resolve_option

pytestmark = pytest.mark.skipif(os.environ.get("TLEARN_SCRATCH_DB_TEST") != "1", reason="scratch-DB test")


async def _never_probe(tag):  # no network: every artifact reports "unreachable"
    return None


@pytest.mark.asyncio
async def test_loader_runs_against_the_k2_schema_and_is_read_only():
    async with AsyncSessionLocal() as db:
        before = (await db.execute(text("select (select count(*) from ai_model_versions), (select count(*) from ai_model_task_bindings), (select count(*) from speaking_evaluation_runs)"))).one()
        res = await rt.load_task_resolution(db, AiTask.SPEAKING_SUBMISSION_EVAL, digest_probe=_never_probe)
        after = (await db.execute(text("select (select count(*) from ai_model_versions), (select count(*) from ai_model_task_bindings), (select count(*) from speaking_evaluation_runs)"))).one()
        await db.rollback()
    assert tuple(before) == tuple(after)
    assert res.task == AiTask.SPEAKING_SUBMISSION_EVAL
    assert all(f.installed_digest is None for f in res.facts), "the probe reported nothing"
    # with no provider digest nothing can be served: every option is refused, no silent default is invented
    for aud in (Audience.STUDENT, Audience.TEACHER):
        assert not any(o.selectable for o in build_options(res.facts, aud))
        with pytest.raises(SelectionError):
            resolve_option(None, res.facts, aud)
