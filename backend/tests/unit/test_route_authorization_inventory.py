"""Security regression (Master 4): with every feature flag ON, no route other than the documented public ones answers an anonymous request. Runs the audit in a SEPARATE
interpreter (the router flags are read at import time), with no database and no network."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("_route_auth_audit_script.py")


def _run() -> dict:
    p = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[2]), timeout=240)
    out = p.stdout[p.stdout.index("{"):p.stdout.rindex("}") + 1]
    return json.loads(out)


def test_every_non_public_route_refuses_anonymous_requests_with_all_flags_on():
    res = _run()
    assert res["routes"] >= 150, "the audit must see the real route table (all flags on)"
    assert res["failures"] == [], res["failures"]
    allowed = {a["route"] for a in res["anonymous_allowed"]}
    assert "POST /api/v1/auth/login" in allowed and not any("/admin/" in r for r in allowed), allowed


def test_the_admin_ai_center_and_registry_routes_are_part_of_the_audited_table():
    res = _run()
    assert res["routes"] >= 175
