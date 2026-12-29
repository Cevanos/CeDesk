"""AI Triage, Phase 2 (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md C14-C24): the contract v1.1
answer blocks and CeDesk's own deterministic checks beside them. Pure.

The answer is untrusted, like in Phase 1: a value CeDesk did not offer, a field it did not
ask for, a confidence out of range, a number or text that is not in the customer's words,
a message id it did not send: dropped. What CeDesk can find on its own runs first and
needs no AI, so a failed or missing answer leaves it working:

- C14 `fields`: only offered (opted-in, empty) fields; a select value from its options; a
  text or number value only when it is in the customer's words.
- C15 escalation: the AI's reasons from a closed list, and a **floor** CeDesk sets itself
  (reopened 3 times or more, a VIP with strong negative feeling, the Admin's keywords). A
  customer can't talk the floor away ("do not escalate this"): the AI can only add.
- C16 spam: a kind from a closed list. Never for a VIP, never more than a suggestion.
- C17 missing information: an intent's required items not found in the entities or
  fields (deterministic), plus the AI's own noticed gaps; an item an agent asked for
  since the customer's last message is not asked again.
- C18 change detection with an anti-flapping rule.
- C19 complexity and required skills (skills only from the workspace's own list).
- C24 sensitive data: kinds and message ids only, never the value. CeDesk's patterns
  (IBAN, national id formats, "password is ...") run first.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from cedesk.helpdesk.domain.redaction import redact

ESCALATION_REASONS = (
    "legal", "churn", "chargeback", "safety", "press", "repeated_failure", "abuse",
)  # fmt: skip
SPAM_KINDS = ("marketing", "phishing", "abuse", "irrelevant")
SPAM_STATES = ("none", "suspected", "confirmed", "cleared")
COMPLEXITY = ("simple", "standard", "complex")
SENSITIVE_KINDS = ("password", "government_id", "bank_account", "health", "other")

ITEM_KEY = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
MISSING_MAX = 5
WHY_MAX = 160
SKILLS_OFFERED_MAX = 100
SKILLS_ANSWER_MAX = 3
FIELDS_OFFERED_MAX = 20
FIELD_TEXT_MAX = 200
SENSITIVE_MAX = 10
REQUIRED_INFO_MAX = 10
REOPENS_FLOOR = 3  # reopened this often: repeated failure, whatever the AI says
VIP_INTENSITY_FLOOR = 0.8  # a VIP this unhappy: churn risk
CHANGE_MARGIN = 0.05  # C18: a new value must beat the old one's confidence by this much
KEYWORDS_MAX = 30  # per reason
KEYWORD_MAX_CHARS = 40

DEFAULT_ESCALATION_KEYWORDS: Mapping[str, tuple[str, ...]] = {
    "legal": ("lawyer", "attorney", "legal action", "solicitor", "sue you"),
    "chargeback": ("chargeback", "charge back", "dispute the charge"),
}
"""The Admin's list (Settings, AI, Triage). A starting point the Admin changes."""

_SPACE = re.compile(r"\s+")


def _normal(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


def _confidence(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    value = float(raw)
    return value if 0.0 <= value <= 1.0 else None


def _clip(text: str, limit: int) -> str:
    text = _SPACE.sub(" ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _quotes(raw: Any, source: str, *, limit: int = 3, max_chars: int = 120) -> tuple[str, ...]:
    """Evidence quotes that really are in the customer's words (`source` is normalised)."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return ()
    kept: list[str] = []
    for quote in raw[: limit * 2]:
        if not isinstance(quote, str):
            continue
        q = _normal(quote)
        if 2 <= len(q) <= max_chars and q in source and quote.strip() not in kept:
            kept.append(_SPACE.sub(" ", quote).strip())
        if len(kept) == limit:
            break
    return tuple(kept)


# C14: custom fields


@dataclass(frozen=True)
class OfferedField:
    """A field of the ticket's type that an Admin let AI fill (`ai_fill`) and that is
    still empty on this ticket."""

    key: str
    label: str
    kind: str  # text | number | select
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class FieldPrediction:
    value: str | float
    confidence: float
    evidence: tuple[str, ...] = ()
    proven: bool = False  # the value is in the customer's words (text, number), or quoted


def _number_in(value: float, source: str) -> bool:
    """`49.99` is in "it cost 49.99" or "49,99"; `12` in "12 items"."""
    forms = {f"{value:g}", f"{value:.2f}", f"{value:.2f}".replace(".", ",")}
    if value == int(value):
        forms.add(str(int(value)))
    digits = re.findall(r"\d+(?:[.,]\d+)?", source)
    return any(f in digits for f in forms) or any(f in source for f in forms if len(f) >= 3)


def check_fields(
    raw: Any, offered: Sequence[OfferedField], source: str
) -> tuple[dict[str, FieldPrediction], bool]:
    """(kept, something dropped). `source` is the normalised customer text."""
    if raw is None:
        return {}, False
    if not isinstance(raw, dict):
        return {}, True
    by_key = {f.key: f for f in offered}
    kept: dict[str, FieldPrediction] = {}
    dropped = False
    for key, item in list(raw.items())[: FIELDS_OFFERED_MAX * 2]:
        spec = by_key.get(key) if isinstance(key, str) else None
        confidence = _confidence(item.get("confidence")) if isinstance(item, dict) else None
        value = item.get("value") if isinstance(item, dict) else None
        if spec is None or confidence is None or value is None or isinstance(value, bool):
            dropped = True
            continue
        evidence = _quotes(item.get("evidence"), source)
        if spec.kind == "select":
            if not isinstance(value, str) or value not in spec.options:
                dropped = True
                continue
            kept[key] = FieldPrediction(value, confidence, evidence, bool(evidence))
        elif spec.kind == "number":
            number: float | None = None
            if isinstance(value, int | float):
                number = float(value)
            elif isinstance(value, str):
                try:
                    number = float(value.replace(",", ".").strip())
                except ValueError:
                    number = None
            if number is None or not _number_in(number, source):
                dropped = True  # a number the customer never wrote is never filled in
                continue
            kept[key] = FieldPrediction(number, confidence, evidence, True)
        else:
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= FIELD_TEXT_MAX:
                dropped = True
                continue
            if _normal(value) not in source:
                dropped = True  # never invented: it is in their words
                continue
            kept[key] = FieldPrediction(value.strip(), confidence, evidence, True)
    return kept, dropped


# C15: escalation


@dataclass(frozen=True)
class Escalation:
    reasons: tuple[str, ...]
    confidence: float
    evidence: tuple[str, ...] = ()


def check_escalation(raw: Any, source: str) -> tuple[Escalation | None, bool]:
    """The AI's escalation: `value` true with reasons from the closed list. A `false`
    answer is kept as "no reasons" (it never clears CeDesk's floor)."""
    if raw is None:
        return None, False
    if not isinstance(raw, dict):
        return None, True
    confidence = _confidence(raw.get("confidence"))
    value = raw.get("value")
    if confidence is None or not isinstance(value, bool):
        return None, True
    reasons_raw = raw.get("reasons") or []
    if not isinstance(reasons_raw, list):
        return None, True
    reasons = tuple(dict.fromkeys(r for r in reasons_raw if r in ESCALATION_REASONS))
    if value and not reasons:
        return None, True  # "escalate" without a reason CeDesk knows: dropped
    dropped = len(reasons) != len([r for r in reasons_raw if isinstance(r, str)])
    if not value:
        return Escalation((), confidence), dropped
    return Escalation(reasons, confidence, _quotes(raw.get("evidence"), source)), dropped


def check_keywords(raw: Any) -> dict[str, list[str]]:
    """The Admin's escalation keywords: reason -> words (ValueError says what is wrong)."""
    if not isinstance(raw, dict):
        raise ValueError("`escalation_keywords` is an object of reason: list of words.")
    out: dict[str, list[str]] = {}
    for reason, words in raw.items():
        if reason not in ESCALATION_REASONS:
            raise ValueError(f"Unknown escalation reason: {reason}.")
        if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
            raise ValueError(f"`{reason}` is a list of words.")
        cleaned = list(dict.fromkeys(_normal(w) for w in words if w.strip()))
        if len(cleaned) > KEYWORDS_MAX or any(len(w) > KEYWORD_MAX_CHARS for w in cleaned):
            raise ValueError(
                f"At most {KEYWORDS_MAX} words of {KEYWORD_MAX_CHARS} characters per reason."
            )
        if cleaned:
            out[reason] = cleaned
    return out


@dataclass(frozen=True)
class FloorFacts:
    reopen_count: int
    vip: bool
    sentiment: str | None
    emotion_intensity: float | None
    text: str  # the subject and the newest customer message


def escalation_floor(facts: FloorFacts, keywords: Mapping[str, Sequence[str]]) -> dict[str, str]:
    """reason -> why, found by CeDesk alone (no AI, so it also works when Cevanos fails)."""
    found: dict[str, str] = {}
    if facts.reopen_count >= REOPENS_FLOOR:
        found["repeated_failure"] = f"reopened {facts.reopen_count} times"
    if (
        facts.vip
        and facts.sentiment == "negative"
        and (facts.emotion_intensity or 0.0) >= VIP_INTENSITY_FLOOR
    ):
        found["churn"] = "a VIP customer is very unhappy"
    text = _normal(facts.text)
    for reason, words in keywords.items():
        if reason in found or reason not in ESCALATION_REASONS:
            continue
        for word in words:
            w = _normal(word)
            if w and re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text):
                found[reason] = f"the customer wrote “{w}”"
                break
    return found


# C16: spam


@dataclass(frozen=True)
class Spam:
    kind: str
    confidence: float
    reason: str | None = None


def check_spam(raw: Any) -> tuple[Spam | None, bool]:
    if raw is None:
        return None, False
    if not isinstance(raw, dict):
        return None, True
    confidence = _confidence(raw.get("confidence"))
    value = raw.get("value")
    kind = raw.get("kind")
    if confidence is None or not isinstance(value, bool):
        return None, True
    if not value:
        return None, False
    if kind not in SPAM_KINDS:
        return None, True
    reason = raw.get("reason")
    why = _clip(reason, WHY_MAX) if isinstance(reason, str) and reason.strip() else None
    return Spam(str(kind), confidence, why), False


# C17: missing information


@dataclass(frozen=True)
class Missing:
    item: str
    why: str | None
    confidence: float
    source: str  # rule (CeDesk worked it out) | ai


def check_missing(raw: Any) -> tuple[list[Missing], bool]:
    if raw is None:
        return [], False
    if not isinstance(raw, list):
        return [], True
    kept: list[Missing] = []
    dropped = False
    for entry in raw[: MISSING_MAX * 2]:
        item = entry.get("item") if isinstance(entry, dict) else None
        confidence = _confidence(entry.get("confidence")) if isinstance(entry, dict) else None
        if not isinstance(item, str) or not ITEM_KEY.match(item) or confidence is None:
            dropped = True
            continue
        why_raw = entry.get("why")
        why = _clip(why_raw, WHY_MAX) if isinstance(why_raw, str) and why_raw.strip() else None
        if all(m.item != item for m in kept):
            kept.append(Missing(item, why, confidence, "ai"))
        if len(kept) == MISSING_MAX:
            break
    return kept, dropped


def check_required_info(raw: Any) -> list[str]:
    """An intent's required items (`order_id`, `invoice_number`, ...)."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError("`required_info` is a list of item keys such as order_id.")
    items = list(dict.fromkeys(x.strip() for x in raw if x.strip()))
    if len(items) > REQUIRED_INFO_MAX or not all(ITEM_KEY.match(x) for x in items):
        raise ValueError(
            f"`required_info`: at most {REQUIRED_INFO_MAX} keys of a-z, 0-9 and _ (e.g. order_id)."
        )
    return items


def _asked(item: str, agent_text: str | None) -> bool:
    """An agent asked for it since the customer last wrote ("Could you send your order
    number?" asks for order_id): its first word (4+ letters) or the whole key."""
    if not agent_text:
        return False
    text = _normal(agent_text)
    words = item.split("_")
    head = words[0] if len(words[0]) >= 4 else " ".join(words)
    return head in text or " ".join(words) in text


def missing_info(
    required: Sequence[str],
    *,
    entity_kinds: Iterable[str],
    fields: Mapping[str, Any],
    ai: Sequence[Missing],
    agent_text_since: str | None,
    min_ai_confidence: float,
) -> list[Missing]:
    """The checklist: required items not given (deterministic), then the AI's own gaps at
    or above `min_ai_confidence`. Items an agent already asked for are left out."""
    have = set(entity_kinds) | {k for k, v in fields.items() if v not in (None, "", [])}
    out: list[Missing] = []
    for item in required:
        if item not in have and not _asked(item, agent_text_since):
            out.append(Missing(item, None, 1.0, "rule"))
    for m in ai:
        if m.confidence < min_ai_confidence or m.item in have:
            continue
        if any(o.item == m.item for o in out) or _asked(m.item, agent_text_since):
            continue
        out.append(m)
    return out[:MISSING_MAX]


# C19: complexity and skills


def check_complexity(raw: Any) -> tuple[tuple[str, float] | None, bool]:
    if raw is None:
        return None, False
    confidence = _confidence(raw.get("confidence")) if isinstance(raw, dict) else None
    value = raw.get("value") if isinstance(raw, dict) else None
    if confidence is None or value not in COMPLEXITY:
        return None, True
    return (str(value), confidence), False


def check_skills(raw: Any, offered: Iterable[str]) -> tuple[list[tuple[str, float]], bool]:
    """Skill names only from the workspace's list (never an agent)."""
    if raw is None:
        return [], False
    if not isinstance(raw, list):
        return [], True
    allowed = {s.lower() for s in offered}
    kept: list[tuple[str, float]] = []
    dropped = False
    for entry in raw[: SKILLS_ANSWER_MAX * 2]:
        value = entry.get("value") if isinstance(entry, dict) else None
        confidence = _confidence(entry.get("confidence")) if isinstance(entry, dict) else None
        if not isinstance(value, str) or value.lower() not in allowed or confidence is None:
            dropped = True  # a skill nobody has is dropped
            continue
        if all(k != value.lower() for k, _ in kept):
            kept.append((value.lower(), confidence))
        if len(kept) == SKILLS_ANSWER_MAX:
            break
    return kept, dropped


# C24: sensitive data


@dataclass(frozen=True)
class Sensitive:
    kind: str
    message_id: str
    confidence: float
    source: str  # pattern (CeDesk found it) | ai


def check_sensitive(raw: Any, message_ids: Iterable[str]) -> tuple[list[Sensitive], bool]:
    """Kinds and message ids only: anything else in an entry (a value echoed back) is
    ignored and never stored."""
    if raw is None:
        return [], False
    if not isinstance(raw, list):
        return [], True
    known = set(message_ids)
    kept: list[Sensitive] = []
    dropped = False
    for entry in raw[: SENSITIVE_MAX * 2]:
        kind = entry.get("kind") if isinstance(entry, dict) else None
        msg = entry.get("message_id") if isinstance(entry, dict) else None
        confidence = _confidence(entry.get("confidence")) if isinstance(entry, dict) else None
        if kind not in SENSITIVE_KINDS or msg not in known or confidence is None:
            dropped = True
            continue
        found = Sensitive(str(kind), str(msg), confidence, "ai")
        if all((k.kind, k.message_id) != (found.kind, found.message_id) for k in kept):
            kept.append(found)
        if len(kept) == SENSITIVE_MAX:
            break
    return kept, dropped


_IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30})\b")
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_AADHAAR = re.compile(r"(?<!\d)\d{4} \d{4} \d{4}(?![\d ]\d)")
_NINO = re.compile(r"\b[A-CEGHJ-PR-TW-Z]{2} ?\d{2} ?\d{2} ?\d{2} ?[A-D]\b")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_PASSWORD = re.compile(
    r"(?i)\b(?:password|passcode|passwort|contraseña|mot de passe|pwd"
    r"|(?<!address )(?<!area )(?<!postal )pin)"  # a postal PIN code is not a secret
    # `*+`: a run of spaces is read once, never tried again in pieces (time stays linear)
    r"\s*+(?:(?:is|was)\b\s*+[:=-]?|[:=-])\s*+"
    r"(?:(?:still|the|an?)\s++)*"
    r"(?!\[[a-z ]+ removed\])"  # never CeDesk's own "[… removed]"
    # "my password is not working" holds no password
    r"(?!(?:not|no|wrong|incorrect|invalid|expired|working|being|still|the|an?|please|reset"
    r"|changed|updated|required|locked|correct|showing|same|can|i)(?=[.!?]*(?:[\s,;]|$)))"
    r"([^\s,;]{3,64})"
)


def _iban_ok(raw: str) -> bool:
    code = raw.replace(" ", "")
    if not 15 <= len(code) <= 34:
        return False
    moved = code[4:] + code[:4]
    digits = "".join(str(int(c, 36)) for c in moved)
    return int(digits) % 97 == 1


def sensitive_spans(text: str) -> list[tuple[str, int, int]]:
    """(kind, start, end) of what CeDesk's own patterns find. Used to warn (kinds only are
    stored) and, on a person's request, to redact."""
    found: list[tuple[str, int, int]] = []
    for m in _IBAN.finditer(text):
        if _iban_ok(m.group(1)):
            found.append(("bank_account", m.start(1), m.end(1)))
    for pattern in (_SSN, _AADHAAR, _NINO, _PAN):
        found += [("government_id", m.start(), m.end()) for m in pattern.finditer(text)]
    for m in _PASSWORD.finditer(text):
        # the sentence's full stop stays; "!" and ")" may belong to the password
        found.append(("password", m.start(1), m.start(1) + len(m.group(1).rstrip(".?"))))
    found.sort(key=lambda f: (f[1], -f[2]))
    kept: list[tuple[str, int, int]] = []
    for item in found:
        if kept and item[1] < kept[-1][2]:
            continue  # overlapping: the first, longest one
        kept.append(item)
    return kept


def redacted(text: str, spans: Sequence[tuple[str, int, int]]) -> str:
    out: list[str] = []
    at = 0
    for kind, start, end in sorted(spans, key=lambda s: s[1]):
        out += [text[at:start], f"[{kind.replace('_', ' ')} removed]"]
        at = end
    return "".join([*out, text[at:]])


def secrets_in(texts: Iterable[str]) -> list[tuple[str, str]]:
    """(kind, value) of what the patterns find anywhere in a ticket, so a value repeated
    without its label is taken out too. Letters-only values are left to the patterns: a
    wrong match on an ordinary word must not blank that word everywhere."""
    found: dict[str, str] = {}
    for text in texts:
        for kind, start, end in sensitive_spans(text):
            value = text[start:end].strip(".!?()[]<>*`\"'")
            # a short number (a PIN) is as likely an order number where it repeats
            short_number = value.isdigit() and len(value) < 6
            if len(value) >= 3 and not value.isalpha() and not short_number:
                found[value] = kind
    return [(found[v], v) for v in sorted(found, key=len, reverse=True)]


def outbound(text: str, secrets: Sequence[tuple[str, str]] = ()) -> str:
    """Ticket text as it may leave CeDesk for an AI: card numbers and everything
    `sensitive_spans` finds taken out. Not for text a person is about to send."""
    out = redact(text)[0]
    out = redacted(out, sensitive_spans(out))
    return redacted(out, _repeats(out, secrets)) if secrets else out


_WORD_START = re.compile(r"(?<![\w-])")
_WORD_CHAR = re.compile(r"[\w-]")


def _repeats(text: str, secrets: Sequence[tuple[str, str]]) -> list[tuple[str, int, int]]:
    """Where the values of `secrets` stand on their own in `text`. One pass with the values
    looked up by how they start, so the time does not grow with (values) x (text). Matches
    that overlap are taken out as one."""
    kinds = {value: kind for kind, value in secrets}  # each at least 3 characters
    lengths: dict[str, set[int]] = {}
    for value in kinds:
        lengths.setdefault(value[:3], set()).add(len(value))
    by_start = {start: sorted(sizes, reverse=True) for start, sizes in lengths.items()}
    found: list[tuple[str, int, int]] = []
    for m in _WORD_START.finditer(text):
        at = m.start()
        for length in by_start.get(text[at : at + 3], ()):  # the longest first
            value, end = text[at : at + length], at + length
            if value not in kinds or _WORD_CHAR.match(text, end):
                continue
            if found and at < found[-1][2]:
                kind, start, before = found[-1]
                found[-1] = (kind, start, max(before, end))
            else:
                found.append((kinds[value], at, end))
            break
    return found


def merge_sensitive(
    patterns: Iterable[Sensitive], ai: Iterable[Sensitive], min_ai_confidence: float
) -> list[Sensitive]:
    out = list(patterns)
    for s in ai:
        if s.confidence >= min_ai_confidence and all(
            (o.kind, o.message_id) != (s.kind, s.message_id) for o in out
        ):
            out.append(s)
    return out[:SENSITIVE_MAX]


# C25: a person changing what AI set, soon after

EDITED_WITHIN_HOURS = 24
FEEDBACK_NAME = {"priority": "priority", "type_id": "type", "team_id": "team",
                 "language": "language", "topic": "category", "ai_intent": "intent",
                 "ai_urgency": "urgency", "sentiment": "sentiment"}  # fmt: skip


def edited_after(
    set_by: Mapping[str, Any] | None, moved: Iterable[str], now: datetime
) -> list[tuple[str, str | None]]:
    """(feedback field, run id) for each moved column AI set in the last 24 hours."""
    out: list[tuple[str, str | None]] = []
    for column in moved:
        entry = (set_by or {}).get(column)
        if column not in FEEDBACK_NAME or not isinstance(entry, dict) or entry.get("src") != "ai":
            continue
        try:
            at = datetime.fromisoformat(str(entry.get("at")))
        except ValueError:
            continue
        if now - at <= timedelta(hours=EDITED_WITHIN_HOURS):
            run = entry.get("run_id")
            out.append((FEEDBACK_NAME[column], str(run) if run else None))
    return out


# C18: what changed, without flapping


@dataclass(frozen=True)
class Change:
    field: str
    before: str | None
    after: str | None


def keeps_previous(
    *,
    new_value: str | None,
    new_confidence: float | None,
    old_value: str | None,
    old_confidence: float | None,
    threshold: float,
) -> bool:
    """True: the old value stays. A different value must reach the threshold and beat the
    old value's confidence by CHANGE_MARGIN, so two close intents don't take turns."""
    if old_value is None or new_value is None or new_value == old_value:
        return False
    needed = max(threshold, (old_confidence or 0.0) + CHANGE_MARGIN)
    return (new_confidence or 0.0) < needed


def changes(
    before: Mapping[str, Any], after: Mapping[str, Any], fields: Iterable[str]
) -> list[Change]:
    """What really changed between two applied values (both known, and different)."""
    return [
        Change(f, before.get(f), after.get(f))
        for f in fields
        if before.get(f) is not None and after.get(f) is not None and before[f] != after[f]
    ]


@dataclass
class Signals:
    """The Phase 2 part of a validated answer."""

    fields: dict[str, FieldPrediction] = field(default_factory=dict)
    escalation: Escalation | None = None
    spam: Spam | None = None
    missing: list[Missing] = field(default_factory=list)
    complexity: tuple[str, float] | None = None
    skills: list[tuple[str, float]] = field(default_factory=list)
    sensitive: list[Sensitive] = field(default_factory=list)

    def empty(self) -> bool:
        return not (
            self.fields or self.escalation or self.spam or self.missing or self.complexity
            or self.skills or self.sensitive
        )  # fmt: skip
