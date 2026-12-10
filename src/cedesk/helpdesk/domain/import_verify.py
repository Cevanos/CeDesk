"""Record checks for an import (PDF 04): every imported ticket against what the source said.

When the importer writes a ticket it records what the source gave, as CeDesk maps it
(`expected`), reads back what was saved (`saved`), and lists what doesn't match
(`compare`). Pure: the framework does the reading and writing.

- **messages**: the source messages kept (empty ones are dropped, `_worth_keeping`). The
  importer's own system lines (where it came from, files kept as links, card numbers
  removed, sync notes) are not messages; CeDesk replies added later are not missing ones,
  so only fewer than expected is a problem.
- **attachments**: the files on the kept messages, copied or kept as a link, plus the .txt
  file of a message too long for CeDesk. Fewer than expected is a problem.
- **tags**: every mapped tag, `imported-<source>` included; past CeDesk's 20 they are in the
  field `more_tags`. A tag in neither place is a problem.
- **status**, **priority**: as mapped.
- **fields**: the keys of the custom fields (and CeDesk's own `more_tags`, `source_*`).
- **csat**: a rating in the source, and none in CeDesk.
"""

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from cedesk.helpdesk.domain.imports import BODY_MAX, Message, Ticket

PROBLEMS: tuple[str, ...] = (
    "messages", "attachments", "tags", "status", "priority", "fields", "csat",
)  # fmt: skip
CHANGED_SINCE_IMPORT = "changed in CeDesk since import"
# How `imports.link_line` starts: a file kept as a link is counted as an attachment.
LINK_PREFIX = "Attachment kept as a link ("


def _split(value: Any) -> list[str]:
    return [x.strip() for x in str(value or "").split(",") if x.strip()]


def expected(
    ticket: Ticket,
    kept: Sequence[Message],
    *,
    status: str,
    priority: str,
    tags: Sequence[str],
    fields: Mapping[str, Any],
) -> dict[str, Any]:
    """What the source gave for a ticket, as CeDesk maps it. `kept`: its messages that are
    imported; `tags`: all its mapped tags (not cut at 20); `fields`: the ticket's fields as
    the importer writes them."""
    long_bodies = sum(1 for m in kept if len((m.body or "").strip()) > BODY_MAX)
    return {
        "messages": len(kept),
        "attachments": sum(len(m.attachments) for m in kept) + long_bodies,
        "tags": sorted(set(tags)),
        "status": status,
        "priority": priority,
        "fields": sorted(fields),
        "csat": ticket.csat is not None,
    }


def saved(
    *,
    messages: int,
    attachments: int,
    links: int,
    status: str,
    priority: str,
    tags: Sequence[str],
    fields: Mapping[str, Any],
    csat: bool,
) -> dict[str, Any]:
    """What CeDesk holds for a ticket, in the shape of `expected`. `messages`: its messages
    that are not system lines; `attachments`: its files; `links`: its file-kept-as-a-link
    lines; the tags in the field `more_tags` count as tags."""
    return {
        "messages": messages,
        "attachments": attachments + links,
        "tags": sorted({*tags, *_split(fields.get("more_tags"))}),
        "status": status,
        "priority": priority,
        "fields": sorted(fields),
        "csat": csat,
    }


def compare(
    want: Mapping[str, Any], have: Mapping[str, Any], *, skip: Collection[str] = ()
) -> list[str]:
    """The problems (in `PROBLEMS` order) between what the source gave (`want`, from
    `expected`) and what CeDesk holds (`have`, from `saved`). `skip`: kinds not checked."""
    out: list[str] = []
    for kind in PROBLEMS:
        if kind in skip or kind not in want:
            continue
        a, b = want[kind], have.get(kind)
        if kind in ("messages", "attachments"):
            bad = int(b or 0) < int(a or 0)
        elif kind in ("tags", "fields"):
            bad = not set(a or ()) <= set(b or ())
        elif kind == "csat":
            bad = bool(a) and not b
        else:
            bad = a != b
        if bad:
            out.append(kind)
    return out


def changed_since_import(now: Sequence[str], at_import: Collection[str]) -> list[str]:
    """Of the problems found by a recheck, those that weren't there when it was imported:
    something was changed in CeDesk since."""
    return [p for p in now if p not in at_import]
