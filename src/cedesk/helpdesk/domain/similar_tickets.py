"""Similar tickets (AI Triage C26). Pure, no database.

Cevanos keeps, per workspace, an index of resolved tickets' AI summaries (D16: the
summary and intent, never a message). CeDesk sends what to add and what to remove, asks
for tickets like one, and checks every answer again: only ticket ids it still has, that
the person may see, never the ticket itself, at or above SCORE_MIN.

Without the index (off, not connected, own AI key, or Cevanos failing) the same panel
shows CeDesk's own match, worked out in the database (no AI, nothing leaves CeDesk):
tickets of the same AI intent in the last FALLBACK_DAYS, scored by what they share with
this one, best first; only those scoring at least LOCAL_SCORE_MIN are shown:

- an entity value (an order id, a product, ...): SHARES_ENTITY
- the same customer: SAME_CONTACT
- words of the subject and AI summary: one point each, at most WORDS_POINTS_MAX
- resolved (it may hold the answer): RESOLVED
"""

import re
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain.redaction import redact

SCORE_MIN = 0.7
SHOWN = 5
ASKED = 10  # asked for more than shown: some may be filtered out here
FALLBACK_DAYS = 90
LOCAL_SCORE_MIN = 3
SHARES_ENTITY = 3
SAME_CONTACT = 2
WORDS_POINTS_MAX = 3
RESOLVED = 1
WORDS_MAX = 12
CANDIDATES = 500  # the newest same-intent tickets scored per request
INDEX_BATCH = 100
DELETE_BATCH = 500
REFS_PAGE = 1000
SUMMARY_MAX = 300
CHECK_EVERY_HOURS = 24


def index_item(
    ticket_id: UUID, summary: str, intent: str | None, resolved_at: datetime | None
) -> dict[str, Any]:
    text = " ".join(redact(summary)[0].split())[:SUMMARY_MAX]
    return {"ref": str(ticket_id), "summary": text, "intent": intent,
            "resolved_at": resolved_at.isoformat() if resolved_at else None}  # fmt: skip


def check_answer(raw: Any, own: UUID) -> list[tuple[UUID, float]]:
    """Cevanos's `{similar: [{ref, score}]}`: valid ids, scores 0..1 at or above
    SCORE_MIN, each once, never the ticket asked about; best first."""
    data = raw.get("data", raw) if isinstance(raw, Mapping) else None
    items = data.get("similar") if isinstance(data, Mapping) else None
    found: dict[UUID, float] = {}
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, Mapping):
            continue
        score = item.get("score")
        if isinstance(score, bool) or not isinstance(score, int | float):
            continue
        if not SCORE_MIN <= float(score) <= 1:
            continue
        try:
            ref = UUID(str(item.get("ref")))
        except ValueError:
            continue
        if ref != own and ref not in found:
            found[ref] = round(float(score), 4)
    return sorted(found.items(), key=lambda x: -x[1])[:ASKED]


def refs_page(raw: Any) -> tuple[list[UUID], str | None]:
    """The nightly check's page: (ids, the next cursor or None)."""
    data = raw.get("data", raw) if isinstance(raw, Mapping) else None
    if not isinstance(data, Mapping):
        return [], None
    out: list[UUID] = []
    for ref in data.get("refs") or ():
        try:
            out.append(UUID(str(ref)))
        except ValueError:
            continue
    after = data.get("next")
    return out, str(after) if isinstance(after, str) and after else None


def entity_values(entities: Iterable[Mapping[str, Any]] | None) -> list[str]:
    """The entity values a fallback match may share (case-folded, each once)."""
    seen: list[str] = []
    for e in entities or ():
        value = str(e.get("value") or "").strip().casefold()
        if 2 <= len(value) <= 120 and value not in seen:
            seen.append(value)
    return seen[:20]


_WORD = re.compile(r"\w{3,40}")
_COMMON = frozenset(
    """the and for with that this have has had was were are you your our not but from
    they them will can could would should please thanks thank hello dear help need want
    still just also about there what when which been does did get got any all one some
    hi regards team support ticket issue problem""".split()
)


def match_words(*texts: str | None) -> list[str]:
    """The words a local match looks for (case-folded, each once, common ones left out).
    Letters, digits and `_` only, so each is safe as a full-text search term."""
    seen: list[str] = []
    for found in (t for t in texts if t):
        for word in _WORD.findall(found.casefold()):
            if word not in _COMMON and word not in seen and not word.startswith("_"):
                seen.append(word)
            if len(seen) == WORDS_MAX:
                return seen
    return seen
