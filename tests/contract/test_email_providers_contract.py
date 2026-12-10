"""Email provider contract tests (email provider plan, section 13, level 3): real accounts,
real email. Off unless `CEDESK_PROVIDER_CONTRACT=1`; each provider runs only when its
settings are given (environment variables below), so one can be checked at a time.

What each proves, that mocked tests can't:

1. CeDesk's settings for the provider are accepted and its connection test passes.
2. An email sent through it arrives, and the Message-ID the recipient sees is CeDesk's own,
   or one the send receipt named (so a customer's answer finds its ticket).
3. The provider's own id is captured (SendGrid "queued as", Mailgun's `id`, SES MessageId):
   printed, to compare with the ids its delivery events carry.

The email is read back from a test mailbox over IMAP (for example a Gmail account with an
app password): `CONTRACT_INBOX_HOST`, `CONTRACT_INBOX_USER`, `CONTRACT_INBOX_PASSWORD`, and
`CONTRACT_TO` (that mailbox's address). Run:

    CEDESK_PROVIDER_CONTRACT=1 CONTRACT_TO=... CONTRACT_INBOX_HOST=imap.gmail.com ... \\
      uv run pytest tests/contract -s

Secrets come from the environment only; nothing is written to disk, and nothing secret is
printed (ids and subjects only).
"""

import email
import email.policy
import imaplib
import os
import time
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import pytest

from cedesk.email_providers.base import Opened
from cedesk.helpdesk.domain import email_providers as rules
from cedesk.helpdesk.service import email_providers as service
from cedesk.mail import OutgoingEmail

pytestmark = pytest.mark.skipif(
    os.environ.get("CEDESK_PROVIDER_CONTRACT") != "1",
    reason="real-account contract tests: set CEDESK_PROVIDER_CONTRACT=1 and the accounts",
)
WAIT_SECONDS = 180


def env(*names: str) -> dict[str, str]:
    """The settings named, or skip this provider when any is missing."""
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        pytest.skip(f"not set: {', '.join(missing)}")
    return {n: os.environ[n] for n in names}


def inbox() -> dict[str, str]:
    return env("CONTRACT_TO", "CONTRACT_INBOX_HOST", "CONTRACT_INBOX_USER",
               "CONTRACT_INBOX_PASSWORD")  # fmt: skip


def received(box: Mapping[str, str], token: str) -> email.message.EmailMessage:
    """The email whose subject carries `token`, read back over IMAP (waits for it)."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        with imaplib.IMAP4_SSL(box["CONTRACT_INBOX_HOST"], 993) as imap:
            imap.login(box["CONTRACT_INBOX_USER"], box["CONTRACT_INBOX_PASSWORD"])
            for folder in ("INBOX", '"[Gmail]/Spam"'):
                if imap.select(folder, readonly=True)[0] != "OK":
                    continue
                _, found = imap.search(None, "SUBJECT", f'"{token}"')
                ids = found[0].split() if found and found[0] else []
                if ids:
                    _, data = imap.fetch(ids[-1], "(BODY.PEEK[HEADER])")
                    raw = next(p[1] for p in data if isinstance(p, tuple))
                    return email.message_from_bytes(raw, policy=email.policy.default)
        time.sleep(10)
    pytest.fail(f"the email {token} didn't arrive within {WAIT_SECONDS} seconds")


async def send_and_read(o: Opened, from_address: str) -> None:
    box = inbox()
    sender = service.adapter(o, service.Options())
    tested = await sender.test()
    assert tested.ok, f"connection test failed: {tested.code}"
    token = f"cedesk-contract-{o.kind}-{uuid4().hex[:10]}"
    domain = from_address.split("@", 1)[1]
    ours = f"<{uuid4()}@{domain}>"
    receipt = await sender.send(OutgoingEmail(
        from_address=from_address, from_name="CeDesk contract test", to=[box["CONTRACT_TO"]],
        cc=[], subject=f"Contract {token}", text=f"Contract test {token}.", message_id=ours,
    ))  # fmt: skip
    print(f"\n{o.kind}: receipt {receipt}")
    got = received(box, token)
    seen = str(got["Message-ID"] or "").strip().lower()
    print(f"{o.kind}: Message-ID seen by the recipient {seen}; ours {ours.lower()}")
    allowed = {
        ours.lower(),
        *(i.lower() for i in (receipt.delivered_message_ids if receipt else ())),
    }
    assert seen in allowed, "the recipient's Message-ID is neither ours nor in the receipt"


def made(kind: str, config: dict[str, Any], secret: str, **extra: Any) -> Opened:
    return Opened(uuid4(), uuid4(), kind, config, secret, **extra)


async def test_custom_smtp_for_example_gmail() -> None:
    s = env("CONTRACT_SMTP_HOST", "CONTRACT_SMTP_USER", "CONTRACT_SMTP_PASSWORD",
            "CONTRACT_SMTP_FROM")  # fmt: skip
    checked = rules.smtp_config({"host": s["CONTRACT_SMTP_HOST"],
                                 "port": int(os.environ.get("CONTRACT_SMTP_PORT", "465")),
                                 "username": s["CONTRACT_SMTP_USER"]}, dev=False)  # fmt: skip
    await send_and_read(made("smtp", checked.config, s["CONTRACT_SMTP_PASSWORD"]),
                        s["CONTRACT_SMTP_FROM"])  # fmt: skip


async def test_amazon_ses() -> None:
    s = env("CONTRACT_SES_REGION", "CONTRACT_SES_KEY_ID", "CONTRACT_SES_SECRET",
            "CONTRACT_SES_FROM")  # fmt: skip
    checked = rules.ses_config({"region": s["CONTRACT_SES_REGION"], "auth": "keys",
                                "access_key_id": s["CONTRACT_SES_KEY_ID"]},
                               external_id="contract")  # fmt: skip
    await send_and_read(made("ses", checked.config, s["CONTRACT_SES_SECRET"]),
                        s["CONTRACT_SES_FROM"])  # fmt: skip


async def test_zoho_mail_sends_and_its_mailbox_can_be_read() -> None:
    s = env("CONTRACT_ZOHO_MAILBOX", "CONTRACT_ZOHO_PASSWORD")
    checked = rules.zoho_config({
        "mailbox": s["CONTRACT_ZOHO_MAILBOX"],
        "account": os.environ.get("CONTRACT_ZOHO_ACCOUNT", "organization"),
        "data_centre": os.environ.get("CONTRACT_ZOHO_DATA_CENTRE", "com"),
    })  # fmt: skip
    o = made("zoho", checked.config, s["CONTRACT_ZOHO_PASSWORD"],
             inbound_config=rules.zoho_imap(checked.config),
             inbound_secret=s["CONTRACT_ZOHO_PASSWORD"])  # fmt: skip
    await send_and_read(o, s["CONTRACT_ZOHO_MAILBOX"])
    from cedesk.email_providers.imap import ImapProvider

    read = await ImapProvider(o, allow_private=False).test()
    assert read.ok, f"Zoho IMAP: {read.code} (imap_disabled: turn IMAP on in Zoho Mail)"


async def test_sendgrid() -> None:
    s = env("CONTRACT_SENDGRID_KEY", "CONTRACT_SENDGRID_FROM")
    rules.sendgrid_key(s["CONTRACT_SENDGRID_KEY"])
    checked = rules.sendgrid_config({})
    await send_and_read(made("sendgrid", checked.config, s["CONTRACT_SENDGRID_KEY"]),
                        s["CONTRACT_SENDGRID_FROM"])  # fmt: skip


async def test_mailgun() -> None:
    s = env("CONTRACT_MAILGUN_KEY", "CONTRACT_MAILGUN_DOMAIN", "CONTRACT_MAILGUN_FROM")
    region = os.environ.get("CONTRACT_MAILGUN_REGION", "us")
    checked = rules.mailgun_config({"domain": s["CONTRACT_MAILGUN_DOMAIN"], "region": region})
    await send_and_read(made("mailgun", checked.config, s["CONTRACT_MAILGUN_KEY"]),
                        s["CONTRACT_MAILGUN_FROM"])  # fmt: skip


async def test_postmark_keeps_our_message_id() -> None:
    s = env("CONTRACT_POSTMARK_TOKEN", "CONTRACT_POSTMARK_FROM")
    rules.postmark_token(s["CONTRACT_POSTMARK_TOKEN"])
    checked = rules.postmark_config(
        {"message_stream": os.environ.get("CONTRACT_POSTMARK_STREAM", "outbound")}
    )
    await send_and_read(made("postmark", checked.config, s["CONTRACT_POSTMARK_TOKEN"]),
                        s["CONTRACT_POSTMARK_FROM"])  # fmt: skip
