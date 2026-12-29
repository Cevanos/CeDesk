"""One customer, one issue (differentiator plan #1): which of a customer's open tickets
are probably about the same thing, and the rules for undoing a merge. Pure rules.

- Candidates are the same customer's open or pending tickets from the last few days (a
  workspace setting, 7 by default). Each is scored: the same topic +2 (not the general
  one), a similar subject +2, the same order number +3, another channel +1. Only a score
  of 3 or more is suggested, at most 5, best first. A topic alone is never enough, and
  nothing is ever merged by itself.
- AI Triage (Phase 2, C21): the same AI intent on both tickets +2. Two tickets with the same
  intent but different order numbers (both have one, none shared) are probably two orders:
  -2. Without AI Triage the intent is unknown and scoring is as before.
- Subject similarity is the trigram similarity `pg_trgm` uses (words padded, chunks of
  three letters, shared / all), computed here: a customer has a handful of open tickets,
  so the database needs no extension or index for it.
- A merge can be undone for 30 days, while neither customer is erased.
- Across languages (AI-native plan Feature 13) the subject never matches, so Cevanos is
  asked, only for a pair in two languages (or one unknown) whose keyword score is below 3,
  at most the 10 newest such candidates. A "same problem" answer at 75% or more counts
  +3, so it is suggested on its own. The AI only suggests: a person merges.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain.triage import GENERAL

WINDOW_DEFAULT = 7
WINDOW_MIN = 1
WINDOW_MAX = 30
SUGGEST_AT = 3
SUGGEST_MAX = 5
CANDIDATES_MAX = 50  # the newest of the customer's open tickets that are scored
SIMILAR_SUBJECT = 0.4
TEXT_CHARS = 5_000  # of the first customer message, read for order numbers
UNMERGE_WINDOW = timedelta(days=30)

SAME_TOPIC = 2
SIMILAR = 2
SAME_ORDER = 3
OTHER_CHANNEL = 1
SAME_INTENT = 2
OTHER_ORDER = -2
SAME_PROBLEM_AI = 3
AI_SHOW_AT = 0.75  # decision D18
AI_CANDIDATES_MAX = 10
AI_TEXT_CHARS = 2_000  # of each ticket's customer text sent to Cevanos (rule 4)

_REPLY_PREFIX = re.compile(r"^\s*((re|fwd?|aw|wg|sv|tr)\s*:\s*)+", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+")
# "order 8392", "Order #A-1234", "order no. 77881", "#8392": letters and digits with at
# least one digit, so "order status" or "#help" is no order number.
_ORDER = re.compile(
    # `++`, `*+`: a run of spaces is read once, so a text full of them stays quick
    r"\border(?:\s++(?:no\.?|number|id|ref))?\s*+[:#]?\s*+([a-z0-9][a-z0-9-]{2,23})"
    r"|#([a-z0-9][a-z0-9-]{2,23})",
    re.IGNORECASE,
)


def normalise_subject(subject: str) -> str:
    """Lower case, accents and "Re:" / "Fwd:" prefixes off, spaces collapsed."""
    text = unicodedata.normalize("NFKD", subject)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _REPLY_PREFIX.sub("", text)
    return " ".join(text.lower().split())


def trigrams(text: str) -> frozenset[str]:
    """pg_trgm's trigrams: each word padded with two spaces before and one after."""
    grams: set[str] = set()
    for word in _WORD.findall(text.lower()):
        padded = f"  {word} "
        grams.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return frozenset(grams)


def similarity(a: str, b: str) -> float:
    """0 (nothing shared) to 1 (the same words), as pg_trgm's `similarity()`."""
    ga, gb = trigrams(normalise_subject(a)), trigrams(normalise_subject(b))
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def order_numbers(texts: Iterable[str | None], fields: Mapping[str, Any] | None) -> frozenset[str]:
    """The order numbers in the subject and first message, and the `order_id` field.
    Upper case, so "a-1234" and "A-1234" are the same order."""
    found: set[str] = set()
    for text in texts:
        for match in _ORDER.finditer(text or ""):
            value = (match.group(1) or match.group(2)).strip("-").upper()
            if any(c.isdigit() for c in value):
                found.add(value)
    order_id = (fields or {}).get("order_id")
    if isinstance(order_id, str | int) and str(order_id).strip():
        found.add(str(order_id).strip().lstrip("#").upper())
    return frozenset(found)


@dataclass(frozen=True)
class Facts:
    """What scoring reads about one ticket."""

    id: UUID
    subject: str
    topic: str | None
    channel: str
    orders: frozenset[str]
    language: str | None = None
    intent: str | None = None  # AI Triage's (C21); None without it


@dataclass(frozen=True)
class Match:
    id: UUID
    score: int
    reasons: tuple[str, ...]
    by_ai: bool = False
    confidence: float | None = None
    languages: tuple[str | None, str | None] | None = None


def score(ticket: Facts, other: Facts) -> Match:
    points = 0
    reasons: list[str] = []
    same_orders = sorted(ticket.orders & other.orders)
    if same_orders:
        points += SAME_ORDER
        reasons.append("same order " + ", ".join(f"#{o}" for o in same_orders[:3]))
    if ticket.topic and ticket.topic == other.topic and ticket.topic != GENERAL:
        points += SAME_TOPIC
        reasons.append(f"same topic: {ticket.topic}")
    if similarity(ticket.subject, other.subject) >= SIMILAR_SUBJECT:
        points += SIMILAR
        reasons.append("similar subject")
    if ticket.channel != other.channel:
        points += OTHER_CHANNEL
        reasons.append(f"also wrote by {other.channel}")
    if ticket.intent and ticket.intent == other.intent:
        points += SAME_INTENT
        reasons.append(f"same request: {ticket.intent}")
        if ticket.orders and other.orders and not same_orders:
            points += OTHER_ORDER
            reasons.append("different order numbers")
    return Match(other.id, points, tuple(reasons))


def scored(ticket: Facts, candidates: Sequence[Facts]) -> list[Match]:
    return [score(ticket, c) for c in candidates if c.id != ticket.id]


def pick(matches: Sequence[Match]) -> list[Match]:
    """The ones worth showing: score 3 or more, best first, at most 5. On a tie the
    earlier one (the caller passes them newest first) wins."""
    kept = [m for m in matches if m.score >= SUGGEST_AT]
    kept.sort(key=lambda m: -m.score)  # stable: ties keep their order
    return kept[:SUGGEST_MAX]


def suggest(ticket: Facts, candidates: Sequence[Facts]) -> list[Match]:
    return pick(scored(ticket, candidates))


# Across languages (Feature 13) ---------------------------------------------------------


def _base(language: str | None) -> str | None:
    return language.split("-")[0].lower() if language else None


def other_language(a: str | None, b: str | None) -> bool:
    """Two languages, or one (or both) unknown: subjects can't be compared."""
    return a is None or b is None or _base(a) != _base(b)


def needs_ai_check(ticket: Facts, other: Facts, match: Match) -> bool:
    """Rule 1: only a pair the keywords can't judge: two languages, below the bar."""
    return other_language(ticket.language, other.language) and match.score < SUGGEST_AT


@dataclass(frozen=True)
class Check:
    """Cevanos's stored answer for a pair."""

    same_problem: bool
    confidence: float
    reason: str | None
    languages: tuple[str | None, str | None]


NAMES = {"en": "English", "hi": "Hindi", "es": "Spanish", "fr": "French", "de": "German",
         "pt": "Portuguese", "it": "Italian", "nl": "Dutch", "ar": "Arabic", "bn": "Bengali",
         "ta": "Tamil", "te": "Telugu", "mr": "Marathi", "gu": "Gujarati", "zh": "Chinese",
         "ja": "Japanese", "ko": "Korean"}  # fmt: skip


def language_name(code: str | None) -> str:
    if not code:
        return "unknown language"
    return NAMES.get(_base(code) or "", code)


def with_ai(match: Match, check: Check | None) -> Match:
    """Rule 3: a "same problem" answer at 75% or more counts +3; anything else changes
    nothing (a "no" never takes points away)."""
    if check is None or not check.same_problem or check.confidence < AI_SHOW_AT:
        return match
    a, b = check.languages
    why = (f"same problem (AI, {language_name(a)} → {language_name(b)}), "
           f"{round(check.confidence * 100)}%")  # fmt: skip
    if check.reason:
        why += f": {check.reason}"
    return Match(match.id, match.score + SAME_PROBLEM_AI, (why, *match.reasons), by_ai=True,
                 confidence=check.confidence, languages=check.languages)  # fmt: skip


def side(subject: str, texts: Sequence[str], language: str | None) -> dict[str, Any]:
    """One ticket as sent (rule 4): its subject and customer text (first message, and the
    newest when there is one more), cut to 2,000 characters. The caller redacts."""
    text = "\n\n".join(t.strip() for t in texts if t and t.strip())
    return {"subject": subject[:300], "text": text[:AI_TEXT_CHARS], "language": language}


def input_hash(body: Mapping[str, Any]) -> str:
    """What was sent, as a hash: the same pair with the same text is never asked twice."""
    blob = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def check_answer(data: Mapping[str, Any]) -> Check:
    """Cevanos's answer, checked (ValueError when it can't be used)."""
    same = data.get("same_problem")
    confidence = data.get("confidence")
    if not isinstance(same, bool):
        raise ValueError("Cevanos didn't say whether it is the same problem.")
    if isinstance(confidence, bool) or not isinstance(confidence, int | float):
        raise ValueError("Cevanos gave no confidence.")
    if not 0 <= float(confidence) <= 1:
        raise ValueError("Cevanos gave a confidence outside 0-1.")
    reason = data.get("reason")
    shown = " ".join(reason.split())[:300] if isinstance(reason, str) and reason.strip() else None
    raw = data.get("languages")
    found: list[str | None] = [None, None]
    if isinstance(raw, list):
        for i, code in enumerate(raw[:2]):
            if isinstance(code, str) and re.fullmatch(r"[a-zA-Z]{2,3}(-[A-Za-z0-9]{2,8})?", code):
                found[i] = code
    return Check(same, round(float(confidence), 2), shown, (found[0], found[1]))


def merge_line(languages: Sequence[str], reply: str) -> str:
    """ "Customer wrote in Hindi and English; replies in Hindi (newest)"."""
    names = [language_name(code) for code in dict.fromkeys(languages)]
    wrote = " and ".join(names) if len(names) <= 2 else ", ".join(names)
    return f"Customer wrote in {wrote}; replies in {language_name(reply)} (newest)"


def pair(a: UUID, b: UUID) -> tuple[UUID, UUID]:
    """The two tickets of a dismissal in one order, so (a, b) and (b, a) are one row."""
    if a == b:
        raise ValueError("A ticket is not a duplicate of itself.")
    return (a, b) if str(a) < str(b) else (b, a)


def check_window(days: int) -> int:
    if not WINDOW_MIN <= days <= WINDOW_MAX:
        raise ValueError(
            f"Look back between {WINDOW_MIN} and {WINDOW_MAX} days for possible duplicates."
        )
    return days


class CannotUnmerge(ValueError):
    """Why this merge can't be undone, in a sentence for the agent."""


def check_unmerge(
    *,
    merged_at: datetime | None,
    now: datetime,
    erased: bool,
    target_merged: bool,
) -> None:
    """`merged_at` None: the merge has no record (made before undo existed)."""
    if merged_at is None:
        raise CannotUnmerge("This merge was made before undo existed and can't be undone.")
    if now - merged_at > UNMERGE_WINDOW:
        raise CannotUnmerge("A merge can be undone for 30 days. This one is older.")
    if erased:
        raise CannotUnmerge("A customer on these tickets was erased, so the merge stays.")
    if target_merged:
        raise CannotUnmerge("The ticket it went into was merged too. Undo that merge first.")
