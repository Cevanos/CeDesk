"""Help-center gaps (AI-native plan Feature 9). Pure rules.

- A public search that finds nothing is kept (words, language, hashed visitor; never an
  IP) for 90 days. The same visitor's same words within an hour count once.
- Once a night, with Cevanos: the last 30 days' ticket subjects (at most 200, redacted),
  the searches that found nothing and the article titles go to Cevanos, which groups the
  questions with no article and drafts one for each. A gap is kept only with at least 3
  examples CeDesk offered (ticket ids and searches); anything else it sends is dropped.
- An article with at least 5 "not helpful" votes in 30 days, and more not helpful than
  helpful, gets a suggested edit (at most 5 articles a night), shown, never applied.
- The AI never publishes: a person makes a draft article from a gap, edits and publishes.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain.ai_triage_signals import outbound as redact

MISS_KEEP = timedelta(days=90)
MISS_REPEAT = timedelta(hours=1)
QUERY_MAX = 200
REASON_MAX = 300
LOOK_BACK = timedelta(days=30)
TICKETS_MAX = 200
SEARCHES_MAX = 200
ARTICLES_MAX = 500
EXAMPLES_MIN = 3
GAPS_MAX = 20
RUN_EVERY = timedelta(hours=24)
EDIT_MIN_NOT_HELPFUL = 5
EDITS_PER_NIGHT = 5
EDIT_REASONS = 20
TITLE_MAX = 200
BODY_MAX = 100_000

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\w)\+?\d[\d ()-]{7,}\d(?!\w)")


def clean_query(q: str | None) -> str | None:
    """The search words as kept: spaces collapsed, lower case, at most 200 characters."""
    if q is None:
        return None
    words = " ".join(q.split()).lower()[:QUERY_MAX]
    return words or None


def clean_reason(reason: str | None, *, helpful: bool) -> str | None:
    """A reason only goes with "not helpful"."""
    if reason is None or not reason.strip():
        return None
    if helpful:
        raise ValueError('A reason goes only with "not helpful".')
    return " ".join(reason.split())[:REASON_MAX]


def subject(text: str) -> str:
    """A ticket subject as sent: card numbers, emails and phone numbers taken out."""
    text = redact(text)
    text = _EMAIL.sub("[email]", text)
    return _PHONE.sub("[phone]", text)[:200]


def needs_edit(helpful: int, not_helpful: int) -> bool:
    return not_helpful >= EDIT_MIN_NOT_HELPFUL and not_helpful > helpful


@dataclass(frozen=True)
class Gap:
    title: str
    ticket_ids: tuple[UUID, ...]
    searches: tuple[str, ...]
    question_count: int
    confidence: float | None
    draft_title: str | None
    draft_body: str | None


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:limit]


def _confidence(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return round(float(value), 2) if 0 <= value <= 1 else None


def check_gaps(
    raw: Sequence[Any],
    offered_tickets: Sequence[UUID],
    offered_searches: Mapping[str, int],
    known_titles: Sequence[str],
) -> list[Gap]:
    """Cevanos's gaps, each kept only with at least 3 offered examples and a title that
    is not already an article (or a dismissed gap). Best first, at most 20."""
    tickets = {str(t): t for t in offered_tickets}
    known = {" ".join(t.lower().split()) for t in known_titles}
    found: list[Gap] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        title = _text(item.get("title"), TITLE_MAX)
        if title is None:
            continue
        key = " ".join(title.lower().split())
        if key in known or key in seen:
            continue
        ids = item.get("ticket_ids")
        listed = ids if isinstance(ids, list) else []
        picked = tuple(dict.fromkeys(tickets[str(i)] for i in listed if str(i) in tickets))
        words = item.get("searches")
        searches = tuple(dict.fromkeys(
            q for q in (clean_query(w) if isinstance(w, str) else None
                        for w in (words if isinstance(words, list) else []))
            if q is not None and q in offered_searches
        ))  # fmt: skip
        if len(picked) + len(searches) < EXAMPLES_MIN:
            continue  # rule 3
        found_draft = item.get("draft")
        draft: Mapping[str, Any] = found_draft if isinstance(found_draft, Mapping) else {}
        count = len(picked) + sum(offered_searches[q] for q in searches)
        found.append(Gap(
            title, picked, searches, count, _confidence(item.get("confidence")),
            _text(draft.get("title"), TITLE_MAX), _text(draft.get("body"), BODY_MAX),
        ))  # fmt: skip
        seen.add(key)
    found.sort(key=lambda g: -g.question_count)
    return found[:GAPS_MAX]


@dataclass(frozen=True)
class Edit:
    title: str
    body: str
    reason: str | None


def check_edit(data: Mapping[str, Any]) -> Edit:
    title = _text(data.get("title"), TITLE_MAX)
    body = _text(data.get("body"), BODY_MAX)
    if title is None or body is None:
        raise ValueError("Cevanos sent no edited article.")
    return Edit(title, body, _text(data.get("reason"), 500))
