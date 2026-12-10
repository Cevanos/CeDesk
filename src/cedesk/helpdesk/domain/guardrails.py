"""Safety checks on everything Cevanos sends back (AI-native plan G4, rule R3). Pure.

Customer text goes to Cevanos as data, in its own field; whatever comes back is checked
here before CeDesk shows, stores or does anything with it. A failed check never "fixes"
an action: the answer is `blocked` and nothing happens (a reply's card numbers are the one
thing removed rather than refused, as on every text that leaves CeDesk).

- `Answer` models: one per kind of Cevanos answer; anything else in it is ignored, a
  missing or wrong field refuses the whole answer (`BadAnswer`).
- `check_reply`: a reply or note the AI wrote. Card numbers removed again; refused for
  links to hosts not on the workspace's list, `javascript:`/`data:` links, HTML, long
  encoded blobs (base64), the workspace's block words, or an empty or too long text.
- `check_ids`: every id the AI names must be one CeDesk offered (articles, teams, tags...).
- `alone`: why the AI may not act on this ticket without a person (VIP, negative mood,
  first contact, reopened too often), even where autonomy says Automatic.
- `check_amount`: an amount within the workspace's limit (money is still never moved by
  CeDesk: rule R8).

`Guardrails` are the workspace's settings (`GET/PUT /ai/guardrails`), defaults below.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from cedesk.helpdesk.domain.redaction import redact

REPLY_MAX = 16_000
WORDS_MAX = 100
WORD_MAX = 60
HOSTS_MAX = 50
REOPENS_MAX = 100
BLOB_MIN = 120  # an unbroken run of base64 letters this long is not prose

_URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>()\"']+")
_BAD_SCHEME = re.compile(r"(?i)\b(?:javascript|data|vbscript|file):")
_HTML = re.compile(r"(?i)<\s*/?\s*(?:script|iframe|style|img|a|div|span|object|embed|form|svg)\b")
_BLOB = re.compile(rf"[A-Za-z0-9+/=_-]{{{BLOB_MIN},}}")
_HOST = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class BadAnswer(ValueError):
    """Cevanos's answer isn't in the shape agreed: nothing is done with it."""


class BadGuardrails(ValueError):
    pass


@dataclass(frozen=True)
class Guardrails:
    link_hosts: tuple[str, ...] = ()  # besides the workspace's own help center
    block_words: tuple[str, ...] = ()
    never_vip: bool = True
    never_negative: bool = True
    never_first_contact: bool = True
    max_reopens: int = 2  # a ticket reopened more often than this needs a person
    max_amount: Decimal | None = None  # None: the AI may propose no amount at all
    currency: str | None = None


DEFAULT = Guardrails()


def _host(value: str) -> str:
    host = value.strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
    if not _HOST.match(host):
        raise BadGuardrails(f"{value!r} is not a host name (like help.example.com).")
    return host


def parse(raw: Mapping[str, Any] | None) -> Guardrails:
    """From storage or a request. Raises BadGuardrails with what is wrong."""
    if not raw:
        return DEFAULT
    found = DEFAULT
    hosts = raw.get("link_hosts", [])
    words = raw.get("block_words", [])
    if not isinstance(hosts, list) or len(hosts) > HOSTS_MAX:
        raise BadGuardrails(f"`link_hosts`: a list of at most {HOSTS_MAX} host names.")
    if not isinstance(words, list) or len(words) > WORDS_MAX:
        raise BadGuardrails(f"`block_words`: a list of at most {WORDS_MAX} words.")
    clean_words = []
    for word in words:
        if not isinstance(word, str) or not word.strip() or len(word) > WORD_MAX:
            raise BadGuardrails(f"Each block word: 1 to {WORD_MAX} letters.")
        clean_words.append(word.strip().lower())
    found = replace(
        found,
        link_hosts=tuple(sorted({_host(str(h)) for h in hosts})),
        block_words=tuple(sorted(set(clean_words))),
    )
    for name in ("never_vip", "never_negative", "never_first_contact"):
        if name in raw:
            if not isinstance(raw[name], bool):
                raise BadGuardrails(f"`{name}`: true or false.")
            found = replace(found, **{name: raw[name]})
    if "max_reopens" in raw:
        value = raw["max_reopens"]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= REOPENS_MAX:
            raise BadGuardrails(f"`max_reopens`: 0 to {REOPENS_MAX}.")
        found = replace(found, max_reopens=value)
    amount, currency = raw.get("max_amount"), raw.get("currency")
    if amount is None and currency is not None:
        raise BadGuardrails("`currency` goes with `max_amount`.")
    if amount is not None:
        try:
            value = Decimal(str(amount))
        except ArithmeticError:
            raise BadGuardrails("`max_amount`: a number.") from None
        if not value.is_finite() or value < 0 or value > Decimal(10) ** 9:
            raise BadGuardrails("`max_amount`: 0 or more.")
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            raise BadGuardrails("`currency`: three capital letters, e.g. USD, with `max_amount`.")
        found = replace(found, max_amount=value, currency=currency)
    return found


def dump(g: Guardrails) -> dict[str, Any]:
    return {
        "link_hosts": list(g.link_hosts),
        "block_words": list(g.block_words),
        "never_vip": g.never_vip,
        "never_negative": g.never_negative,
        "never_first_contact": g.never_first_contact,
        "max_reopens": g.max_reopens,
        "max_amount": str(g.max_amount) if g.max_amount is not None else None,
        "currency": g.currency,
    }


# Answers


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class DraftAnswer(_Answer):
    text: str = Field(min_length=1, max_length=REPLY_MAX)
    confidence: float = Field(ge=0, le=1)
    sources: list[str] = Field(default_factory=list, max_length=20)


class SentenceAnswer(_Answer):
    text: str = Field(min_length=1, max_length=600)


class RuleAnswer(_Answer):
    rule: dict[str, Any]
    explanation: str = Field(default="", max_length=1000)
    unsure: list[str] = Field(default_factory=list, max_length=20)
    confidence: float = Field(default=0.5, ge=0, le=1)


class IntentAnswer(_Answer):
    """Feature 6: what the sentence asks for; checked in domain/ask.py before any use."""

    type: str = Field(max_length=40)
    filter: dict[str, Any] | None = None
    report: dict[str, Any] | None = None
    change: dict[str, Any] | None = None
    reason: str | None = Field(default=None, max_length=300)


class ReportSummaryAnswer(_Answer):
    """Feature 7; numbers checked in domain/ai_summary.py."""

    text: str = Field(min_length=1, max_length=2000)
    suggestion: str | None = Field(default=None, max_length=500)


class ImportMapAnswer(_Answer):
    """Feature 8; each entry is checked in domain/import_map.py."""

    groups: list[Any] = Field(default_factory=list, max_length=1000)
    tags: list[Any] = Field(default_factory=list, max_length=1000)
    fields: list[Any] = Field(default_factory=list, max_length=1000)


class GapsAnswer(_Answer):
    """Feature 9; each gap is checked in domain/help_gaps.py."""

    gaps: list[Any] = Field(default_factory=list, max_length=100)


class ArticleAnswer(_Answer):
    """Feature 9: a suggested edit; checked in domain/help_gaps.py."""

    title: str = Field(default="", max_length=400)
    body: str = Field(default="", max_length=100_000)
    reason: str | None = Field(default=None, max_length=1000)


class HandoverInsightsAnswer(_Answer):
    """Feature W1; each is checked in domain/handover_insights.py."""

    insights: list[Any] = Field(default_factory=list, max_length=100)


class SuggestionAnswer(_Answer):
    """Feature W1: the id Cevanos gave the suggestion."""

    id: str = Field(min_length=1, max_length=200)


def read[A: _Answer](model: type[A], raw: Any) -> A:
    """Cevanos's `{"data": {...}}` as `model`, or BadAnswer."""
    data = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(data, dict):
        raise BadAnswer("Cevanos sent an answer CeDesk can't read.")
    try:
        return model.model_validate(data)
    except ValidationError:
        raise BadAnswer("Cevanos sent an answer CeDesk can't read.") from None


# Checks


@dataclass(frozen=True)
class Checked:
    text: str  # card numbers removed
    problems: list[str] = field(default_factory=list)  # empty: passed

    @property
    def passed(self) -> bool:
        return not self.problems


def _allowed(host: str, allowed: Iterable[str]) -> bool:
    return any(host == a or host.endswith("." + a) for a in allowed)


def check_reply(text: str, g: Guardrails, *, own_hosts: Iterable[str] = ()) -> Checked:
    """A reply or note written by the AI, before anyone sees it."""
    cleaned, _ = redact(text)
    problems: list[str] = []
    if not cleaned.strip():
        problems.append("empty")
    if len(cleaned) > REPLY_MAX:
        problems.append("too_long")
    hosts = (*g.link_hosts, *(h.lower() for h in own_hosts))
    for match in _URL.finditer(cleaned):
        url = match.group(0)
        host = (urlsplit(url if "://" in url else "http://" + url).hostname or "").lower()
        if not host or not _allowed(host, hosts):
            problems.append("link_not_allowed")
            break
    if _BAD_SCHEME.search(cleaned):
        problems.append("unsafe_link")
    if _HTML.search(cleaned):
        problems.append("html")
    if _BLOB.search(cleaned.replace("[card number removed]", "")):
        problems.append("encoded_text")
    lowered = cleaned.lower()
    if any(re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", lowered) for w in g.block_words):
        problems.append("block_word")
    return Checked(cleaned, sorted(set(problems)))


def check_ids(named: Iterable[str], offered: Iterable[str]) -> list[str]:
    """The ids the AI named that CeDesk offered (others are dropped, never followed)."""
    allowed = set(offered)
    seen: list[str] = []
    for item in named:
        if item in allowed and item not in seen:
            seen.append(item)
    return seen


@dataclass(frozen=True)
class TicketFacts:
    vip: bool = False
    sentiment: str | None = None
    first_contact: bool = False
    reopen_count: int = 0


def alone(facts: TicketFacts, g: Guardrails) -> list[str]:
    """Why the AI may not act on this ticket by itself (empty: it may)."""
    why = []
    if g.never_vip and facts.vip:
        why.append("vip")
    if g.never_negative and facts.sentiment == "negative":
        why.append("negative")
    if g.never_first_contact and facts.first_contact:
        why.append("first_contact")
    if facts.reopen_count > g.max_reopens:
        why.append("reopened")
    return why


def check_amount(amount: Decimal, currency: str, g: Guardrails) -> bool:
    return (
        g.max_amount is not None and currency == g.currency and Decimal(0) <= amount <= g.max_amount
    )
