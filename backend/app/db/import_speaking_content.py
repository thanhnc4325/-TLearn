"""Imports the SpeakUp Speaking Practice content catalog (categories,
topics, vocabulary, reference sentences, questions) from CSV into
PostgreSQL. Safe to re-run (see speaking_content_import_service.py's
module docstring for the exact idempotency semantics).

Run with:
    python -m app.db.import_speaking_content [--dry-run] [--data-dir PATH]

Default --data-dir is `settings.speaking_content_data_dir`
(SPEAKING_CONTENT_DATA_DIR env var), which resolves to the repo's own
`data/speakup/` directory (bind-mounted read-only into the api container
at /app/data/speakup — see docker-compose.yml).
"""

import argparse
import asyncio
from pathlib import Path

from app.core.config import get_settings
from app.db.session import AsyncSessionLocal
from app.services.speaking_content_import_service import import_speakup_content


async def run(*, data_dir: Path, dry_run: bool) -> None:
    async with AsyncSessionLocal() as db:
        report = await import_speakup_content(db, data_dir=data_dir, dry_run=dry_run)
        if dry_run:
            await db.rollback()
        else:
            await db.commit()
    print(report.summary_text())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=str,
        default=None,
        help="Override the configured speaking_content_data_dir setting.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be imported without writing anything to the database.",
    )
    args = parser.parse_args()

    settings = get_settings()
    data_dir = Path(args.data_dir or settings.speaking_content_data_dir)
    asyncio.run(run(data_dir=data_dir, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
