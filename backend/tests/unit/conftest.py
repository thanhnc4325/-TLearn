"""Unit-test defaults for the Speaking pipeline's two new, infrastructure-touching helpers (F-4):
* `_still_processing` runs `SELECT ... FOR UPDATE` and `touch_lease` writes a Redis key. The pipeline unit tests use MagicMock sessions and no Redis, so both are neutralised here
  (the real behaviour is covered by tests/integration/test_final_integration_pg.py against PostgreSQL + Redis and by tests/unit/test_processing_recovery.py).
* A test that exercises either helper itself opts out with `@pytest.mark.real_pipeline_guards`.
"""
import sys
from unittest.mock import AsyncMock

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "real_pipeline_guards: do not neutralise the pipeline's F-4 race guard / lease helpers")


@pytest.fixture(autouse=True)
def _neutralise_pipeline_infrastructure_helpers(request, monkeypatch):
    if request.node.get_closest_marker("real_pipeline_guards"):
        return
    mod = sys.modules.get("app.services.speaking.pipeline")
    if mod is not None:
        monkeypatch.setattr(mod, "_still_processing", AsyncMock(return_value=True))
        monkeypatch.setattr(mod, "touch_lease", AsyncMock(return_value=None))
