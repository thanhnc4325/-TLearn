"""Round 17: outgoing mail abstraction.

There is deliberately NO real e-mail provider here: which provider, its credentials and the permission to send real e-mail are owner decisions
that have not been made. A provider is added later by implementing `MailTransport.send` and selecting it in `get_mail_transport()`.

Transports:
* DisabledTransport (default): sends nothing and says so (`MailResult(sent=False)`); the caller still behaves identically towards the user.
* LocalOutboxTransport (development/test only, enforced by Settings): writes each message as one JSON file in MAIL_OUTBOX_DIR so a developer or an
  automated test can read it. It never contacts a network service.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from app.core.config import get_settings

logger = logging.getLogger("tlearn.mail")


@dataclass(frozen=True)
class MailMessage:
    to: str
    subject: str
    text: str
    html: str
    category: str  # e.g. "password_reset" (for logs; never the content)


@dataclass(frozen=True)
class MailResult:
    sent: bool
    transport: str
    reference: str | None = None


class MailTransport(Protocol):
    name: str

    async def send(self, message: MailMessage) -> MailResult: ...


class DisabledTransport:
    name = "disabled"

    async def send(self, message: MailMessage) -> MailResult:
        logger.info("mail not sent: transport disabled category=%s", message.category)
        return MailResult(sent=False, transport=self.name)


class LocalOutboxTransport:
    name = "local_outbox"

    def __init__(self, directory: str) -> None:
        self.directory = Path(directory)

    async def send(self, message: MailMessage) -> MailResult:
        self.directory.mkdir(parents=True, exist_ok=True)
        ref = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}-{uuid.uuid4().hex[:8]}"
        path = self.directory / f"{ref}.json"
        tmp = path.with_suffix(".tmp")
        payload = {"reference": ref, "createdAt": datetime.now(UTC).isoformat(), "from": get_settings().mail_from, **asdict(message)}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)  # readers never see a half-written file
        logger.info("mail written to local outbox category=%s reference=%s", message.category, ref)
        return MailResult(sent=True, transport=self.name, reference=ref)


def get_mail_transport() -> MailTransport:
    settings = get_settings()
    if settings.mail_transport == "local_outbox":
        return LocalOutboxTransport(settings.mail_outbox_dir)
    return DisabledTransport()
