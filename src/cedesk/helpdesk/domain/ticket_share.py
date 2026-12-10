"""Sharing a portal ticket with colleagues (whitespace item 21): rules with no database.

The requester (the ticket's customer) invites a colleague by email as `view` (read the
conversation) or `reply` (read and write). The colleague signs in with the usual emailed
code. Nothing is granted by email domain or by being copied on an email, and there are no
public links.
"""

import hashlib
from datetime import date
from typing import Literal

Role = Literal["view", "reply"]
ROLES: tuple[Role, ...] = ("view", "reply")

MAX_ACTIVE = 20  # people a ticket is shared with at once
INVITES_PER_HOUR = 20  # per requester
INVITES_PER_DAY_WORKSPACE = 500  # new shares in a workspace per day
NOTICE_PREFIX = "<ticket-share-"
AUDIT_ACTOR = "Portal customer"  # no name or email: the audit log can't be erased

ONLY_REQUESTER = "Only the person who opened this ticket can share it."
VIEW_ONLY = "You can view this ticket but not reply."
OWN_ADDRESS = "That is your own address."


def notice_header_id(ticket_id: object, contact_id: object, day: date, from_address: str) -> str:
    """One invite email per ticket and person per day: the same id, so a second one is
    recognised as already queued."""
    key = f"{ticket_id}:{contact_id}:{day.isoformat()}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    domain = from_address.rsplit("@", 1)[-1] or "cedesk.local"
    return f"{NOTICE_PREFIX}{digest}@{domain}>"


def invite_subject(label: str) -> str:
    """No ticket subject: that is text the requester typed."""
    return f"You can open support request {label}"


def invite_email(workspace_name: str, label: str, link: str) -> str:
    """Nothing the requester typed (no name, no note): a person on this address was given
    access, and signing in proves the address is theirs."""
    return (
        f"Someone shared support request {label} with this email address on "
        f"{workspace_name} support.\n\n"
        f"Open it here: {link}\n\n"
        "You'll be asked for a sign-in code sent to this email address. "
        "If you weren't expecting this, ignore this email.\n"
    )
