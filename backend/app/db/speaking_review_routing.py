"""Maintenance command: show, enable or disable the automatic routing of Speaking submissions to one Teacher and one Admin. Must run with the MIGRATOR database identity (the application role may only read the configuration).

  python -m app.db.speaking_review_routing show
  python -m app.db.speaking_review_routing enable --teacher <user id> --admin <user id> --reason "..."
  python -m app.db.speaking_review_routing disable --reason "..."

Append-only: each change is a new row. It never creates, changes or unlocks an account, never writes a consent and prints no name, e-mail or credential.
"""
from __future__ import annotations

import argparse
import asyncio
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings


async def run(a: argparse.Namespace) -> None:
    engine = create_async_engine(get_settings().sqlalchemy_database_url)
    try:
        async with engine.begin() as c:
            if a.command == "enable":
                await c.execute(text("insert into speaking_review_routing (enabled, teacher_id, admin_id, reason) values (true, :t, :m, :r)"), {"t": a.teacher, "m": a.admin, "r": a.reason})
            elif a.command == "disable":
                await c.execute(text("insert into speaking_review_routing (enabled, teacher_id, admin_id, reason) select false, teacher_id, admin_id, :r from speaking_review_routing order by seq desc limit 1"), {"r": a.reason})
            rows = (await c.execute(text("select seq, enabled, teacher_id, admin_id, enrol_from, reason from speaking_review_routing order by seq"))).all()
        for r in rows:
            print(f"seq={r.seq} enabled={r.enabled} teacher={r.teacher_id} admin={r.admin_id} enrol_from={r.enrol_from.isoformat()} reason={r.reason!r}")
        print(f"rows={len(rows)}")
    finally:
        await engine.dispose()


def main() -> None:
    p = argparse.ArgumentParser(description="Routing of Speaking submissions to the reviewing Teacher and Admin")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("show")
    e = sub.add_parser("enable")
    e.add_argument("--teacher", type=uuid.UUID, required=True)
    e.add_argument("--admin", type=uuid.UUID, required=True)
    e.add_argument("--reason", required=True)
    sub.add_parser("disable").add_argument("--reason", required=True)
    asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    main()
