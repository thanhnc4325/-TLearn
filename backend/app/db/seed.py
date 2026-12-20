"""Development-only database seeder for synthetic demo personas.

Safety rules:
- Refuses to run unless ``ENVIRONMENT`` is ``development`` or ``test``.
- Passwords are NEVER hardcoded; provide them via environment variables:
  ``SEED_STUDENT_PASSWORD``, ``SEED_TEACHER_PASSWORD``, ``SEED_ADMIN_PASSWORD``.
- Passwords are never printed to stdout.

Usage:
    SEED_STUDENT_PASSWORD=... SEED_TEACHER_PASSWORD=... SEED_ADMIN_PASSWORD=... \\
        python -m app.db.seed
"""

import asyncio
import os
import sys

from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.session import AsyncSessionLocal
from app.models.enums import UserRole
from app.models.user import User

DEMO_USER_SPECS = [
    {
        "email": "student.demo@example.com",
        "full_name": "Demo Student",
        "role": UserRole.STUDENT,
        "password_env": "SEED_STUDENT_PASSWORD",
    },
    {
        "email": "teacher.demo@example.com",
        "full_name": "Demo Teacher",
        "role": UserRole.TEACHER,
        "password_env": "SEED_TEACHER_PASSWORD",
    },
    {
        "email": "admin.demo@example.com",
        "full_name": "Demo Admin",
        "role": UserRole.ADMIN,
        "password_env": "SEED_ADMIN_PASSWORD",
    },
]


def _load_password(env_name: str) -> str:
    value = os.environ.get(env_name, "").strip()
    if len(value) < 8:
        raise RuntimeError(
            f"Missing or too-short password in environment variable {env_name} (min 8 chars)."
        )
    return value


async def seed() -> None:
    settings = get_settings()
    if settings.environment not in {"development", "test"}:
        print(
            f"Refusing to run demo seeder in ENVIRONMENT={settings.environment!r}. "
            "Allowed: development, test.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    passwords = {spec["email"]: _load_password(spec["password_env"]) for spec in DEMO_USER_SPECS}

    async with AsyncSessionLocal() as db:
        for spec in DEMO_USER_SPECS:
            existing = await db.scalar(select(User).where(User.email == spec["email"]))
            if existing is not None:
                print(f"skip existing: {spec['email']}")
                continue
            db.add(
                User(
                    email=spec["email"],
                    hashed_password=hash_password(passwords[spec["email"]]),
                    full_name=spec["full_name"],
                    role=spec["role"],
                )
            )
            print(f"created: {spec['email']} (role={spec['role'].value})")
        await db.commit()


if __name__ == "__main__":
    asyncio.run(seed())
