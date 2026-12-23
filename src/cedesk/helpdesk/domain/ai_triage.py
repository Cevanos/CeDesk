"""AI Triage, Phase 1 (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md). Pure.

CeDesk has no AI of its own: a background job sends the ticket to Cevanos
(`POST /v1/tickets/triage`, contract `docs/developers/11-ai-triage-contract-v1.md`) with the
closed lists the answer must come from. This module holds every rule about that, without
I/O:

- `Settings`: the workspace's AI Triage settings (`hd_triage_settings`), with their
  defaults. The mode is `off` until an Admin turns it on (D14); `automatic` is refused
  unless the server allows it (`automatic_allowed`, off by default until the release gates
  are met, plan 15.6).
- `request_body`: what is sent. Customer words only as data, card numbers removed again,
  at most 20 messages of 5,000 characters; no agent names, emails or notes.
- `validate`: Cevanos's answer, field by field. A value that is not one CeDesk offered, an
  id it did not send, a confidence out of range, an evidence quote that is not in the
  customer's words: that field (or quote) is dropped, the rest is kept. Nothing an answer
  says can change settings, lists or permissions (customer text is untrusted data).
- `decide`: what a stored run may do to the ticket. Precedence is **person > rule > AI**:
  a field a person set (`set_by`) is never changed by AI; a field an "AI Triage finished"
  rule changed in this run is left to the rule. Lowering priority is never automatic.
  Observe changes nothing.
- `no_reply_check`: CeDesk's own safety floor for "no reply needed" (C13): a message with
  a question or a problem in it ("Thanks, but my refund is still missing") is never "no
  reply needed", whatever the AI said. It never closes a ticket.

Nothing here (prompts, model choice, calibration) is Cevanos's proprietary logic: this is
the public contract and CeDesk's checks on the answer.
"""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from cedesk.helpdesk.domain import ai_triage_assist as assist_rules
from cedesk.helpdesk.domain import ai_triage_signals as sig
from cedesk.helpdesk.domain.redaction import redact
from cedesk.helpdesk.domain.tickets import LANGUAGE, Channel, Priority, Sentiment

CONTRACT_VERSION = "1.2"  # Phase 3: additive to 1.1, itself additive to 1.0 (plan 7.7)


class TriageError(ValueError):
    """A setting or an intent that can't be saved; the message says why."""


class Mode(StrEnum):
    off = "off"
    observe = "observe"  # store and show to Admins only; change nothing
    suggest = "suggest"  # data fields written; actions only proposed
    automatic = "automatic"  # actions carried out where autonomy and limits allow


class Trigger(StrEnum):
    created = "created"
    reply = "reply"
    reopen = "reopen"  # Phase 2
    manual = "manual"
    backfill = "backfill"  # Phase 3


class Capability(StrEnum):
    intent = "intent"  # C1
    category = "category"  # C2
    urgency = "urgency"  # C3
    sentiment = "sentiment"  # C4
    emotion = "emotion"  # C4
    team = "team"  # C5 (C6: the routing engine picks the agent)
    tags = "tags"  # C7
    type = "type"  # C8
    language = "language"  # C9
    summary = "summary"  # C10
    entities = "entities"  # C11
    history_signals = "history_signals"  # C12
    no_reply_needed = "no_reply_needed"  # C13
    fields = "fields"  # C14 (Phase 2 from here)
    escalation = "escalation"  # C15
    spam = "spam"  # C16
    missing_info = "missing_info"  # C17
    complexity = "complexity"  # C19
    required_skills = "required_skills"  # C19
    sensitive = "sensitive"  # C24
    next_action = "next_action"  # C28 (Phase 3 from here)
    macro_suggestions = "macro_suggestions"  # C30
    article_suggestions = "article_suggestions"  # C31
    ai_resolvable = "ai_resolvable"  # C29


PHASE2 = frozenset({
    Capability.fields, Capability.escalation, Capability.spam, Capability.missing_info,
    Capability.complexity, Capability.required_skills, Capability.sensitive,
})  # fmt: skip
PHASE3 = frozenset({
    Capability.next_action, Capability.macro_suggestions, Capability.article_suggestions,
    Capability.ai_resolvable,
})  # fmt: skip
PHASE1 = frozenset(Capability) - PHASE2 - PHASE3
ALL_CAPABILITIES = frozenset(Capability)
DEFAULT_CHANNELS = frozenset(c for c in Channel if c is not Channel.phone)
DEFAULT_THRESHOLDS: Mapping[str, float] = {
    "intent": 0.7, "category": 0.75, "urgency": 0.85, "sentiment": 0.7, "emotion": 0.7,
    "team": 0.85, "tags": 0.8, "type": 0.85, "language": 0.8, "summary": 0.5,
    "entities": 0.8, "history_signals": 0.7, "no_reply_needed": 0.9,
    "fields": 0.9, "escalation": 0.85, "spam": 0.8, "missing_info": 0.7, "complexity": 0.75,
    "required_skills": 0.75, "sensitive": 0.7,
    "next_action": 0.7, "macro_suggestions": 0.6, "article_suggestions": 0.7, "ai_resolvable": 0.9,
}  # fmt: skip
TRANSLATE_AT = 0.9  # C23: the language must be this sure before anything is translated
LANGUAGE_SKILLS_DEFAULT: Mapping[str, str] = {"hi": "hindi"}  # md W6, now workspace data
LANGUAGE_SKILLS_MAX = 50
SKILL_NAME = re.compile(r"^[a-z0-9][a-z0-9 _-]{0,39}$")
"""Placeholders until calibrated on the golden set (plan 9.3, 15.6)."""
THRESHOLD_MIN, THRESHOLD_MAX = 0.5, 0.99
SUGGEST_FLOOR = 0.5
"""Below this a prediction is stored but never shown as a suggestion (plan 9.3)."""

MESSAGES_MAX = 20
MESSAGE_CHARS = 5_000
INTENTS_MAX = 100
TAGS_OFFERED_MAX = 200
TEAMS_MAX = 50
TYPES_MAX = 50
REASON_MAX = 200
EVIDENCE_MAX = 3
QUOTE_MAX = 120
SUMMARY_MAX = 300
ENTITIES_MAX = 20
ENTITY_VALUE_MAX = 120
TAGS_ANSWER_MAX = 5
MANUAL_EVERY_SECONDS = 60  # one manual re-triage a minute per ticket
STALE_AFTER_SECONDS = 15 * 60

ENTITY_KINDS = (
    "order_id", "invoice_number", "product", "tracking_number", "account_id", "amount", "date",
)  # fmt: skip
EMOTIONS = (
    "frustrated", "angry", "anxious", "confused", "disappointed", "sad", "happy", "grateful",
    "calm",
)  # fmt: skip
NO_REPLY_KINDS = ("thanks", "acknowledgement", "auto_reply", "closing", "other")
_ORDER = {Priority.low: 0, Priority.medium: 1, Priority.high: 2, Priority.urgent: 3}
INTENT_KEY = re.compile(r"^[a-z0-9_]{2,40}$")


# Settings


@dataclass(frozen=True)
class Settings:
    mode: Mode = Mode.off
    capabilities: frozenset[Capability] = ALL_CAPABILITIES  # a saved Phase 1 list stays
    thresholds: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_THRESHOLDS))
    channels: frozenset[Channel] = DEFAULT_CHANNELS
    send_history: bool = True
    store_summary: bool = True
    retention_days: int = 180
    debounce_seconds: int = 60
    max_runs_per_ticket_day: int = 10
    retriage_on_reply: bool = True
    rules_in_suggest: bool = False  # D6
    observe_visible_to_agents: bool = False  # D21
    # Phase 2
    retriage_on_reopen: bool = True  # C18
    escalation_notify: bool = True  # C15: supervisors are told (once per reason a day)
    escalation_keywords: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: dict(sig.DEFAULT_ESCALATION_KEYWORDS)
    )
    language_skills: Mapping[str, str] = field(
        default_factory=lambda: dict(LANGUAGE_SKILLS_DEFAULT)
    )  # C9/C23, BE-18: language code -> agent skill
    auto_translate: bool = False  # C23: off until an Admin turns it on (credits)
    learn_from_corrections: bool = True  # C25
    # Phase 3: both off until an Admin turns them on
    similar_index: bool = False  # C26: summaries go to Cevanos's similar-ticket index
    agent_suggestions: bool = False  # C27: "who could take this" (CeDesk data only)

    def threshold(self, capability: str) -> float:
        return float(self.thresholds.get(capability, DEFAULT_THRESHOLDS.get(capability, 0.8)))

    def runs_rules(self) -> bool:
        """Whether "AI Triage finished" rules run: never in Observe (plan 8.1)."""
        return self.mode is Mode.automatic or (self.mode is Mode.suggest and self.rules_in_suggest)


def effective_mode(mode: Mode, automatic_allowed: bool) -> Mode:
    """Automatic is Suggest on a server that has not enabled it (release gate)."""
    return Mode.suggest if mode is Mode.automatic and not automatic_allowed else mode


def parse_settings(row: Mapping[Any, Any] | None) -> Settings:
    """The stored row (or none: the defaults). Unknown stored values fall back safely."""
    if row is None:
        return Settings()
    caps = row.get("capabilities")
    chans = row.get("channels")
    thresholds = dict(DEFAULT_THRESHOLDS)
    for key, value in dict(row.get("thresholds") or {}).items():
        if key in DEFAULT_THRESHOLDS and isinstance(value, int | float):
            thresholds[key] = float(value)
    return Settings(
        mode=Mode(row["mode"]) if row.get("mode") in Mode.__members__ else Mode.off,
        capabilities=(
            frozenset(Capability(c) for c in caps if c in Capability.__members__)
            if caps is not None
            else ALL_CAPABILITIES
        ),
        thresholds=thresholds,
        channels=(
            frozenset(Channel(c) for c in chans if c in Channel.__members__)
            if chans is not None
            else DEFAULT_CHANNELS
        ),
        send_history=bool(row.get("send_history", True)),
        store_summary=bool(row.get("store_summary", True)),
        retention_days=int(row.get("retention_days") or 180),
        debounce_seconds=int(row.get("debounce_seconds") or 0),
        max_runs_per_ticket_day=int(row.get("max_runs_per_ticket_day") or 10),
        retriage_on_reply=bool(row.get("retriage_on_reply", True)),
        rules_in_suggest=bool(row.get("rules_in_suggest", False)),
        observe_visible_to_agents=bool(row.get("observe_visible_to_agents", False)),
        retriage_on_reopen=bool(row.get("retriage_on_reopen", True)),
        escalation_notify=bool(row.get("escalation_notify", True)),
        escalation_keywords=_stored_keywords(row.get("escalation_keywords")),
        language_skills=_stored_language_skills(row.get("language_skills")),
        auto_translate=bool(row.get("auto_translate", False)),
        learn_from_corrections=bool(row.get("learn_from_corrections", True)),
        similar_index=bool(row.get("similar_index", False)),
        agent_suggestions=bool(row.get("agent_suggestions", False)),
    )


def _stored_keywords(raw: Any) -> dict[str, tuple[str, ...]]:
    if raw is None:
        return dict(sig.DEFAULT_ESCALATION_KEYWORDS)
    try:
        return {k: tuple(v) for k, v in sig.check_keywords(raw).items()}
    except ValueError:
        return dict(sig.DEFAULT_ESCALATION_KEYWORDS)


def check_language_skills(raw: Any) -> dict[str, str]:
    """language code -> skill name ("de": "german"). TriageError says what is wrong."""
    if not isinstance(raw, dict) or len(raw) > LANGUAGE_SKILLS_MAX:
        raise TriageError(
            f"`language_skills` is an object of language code: skill (at most "
            f"{LANGUAGE_SKILLS_MAX})."
        )
    out: dict[str, str] = {}
    for code, skill in raw.items():
        if not isinstance(code, str) or not LANGUAGE.match(code.lower()):
            raise TriageError(f"`{code}` is not a language code such as de or pt-BR.")
        name = " ".join(str(skill).strip().lower().split()) if isinstance(skill, str) else ""
        if not SKILL_NAME.match(name):
            raise TriageError(f"The skill for {code} is 1-40 letters, digits, spaces, - or _.")
        out[code.lower()] = name
    return out


def _stored_language_skills(raw: Any) -> dict[str, str]:
    if raw is None:
        return dict(LANGUAGE_SKILLS_DEFAULT)
    try:
        return check_language_skills(raw)
    except TriageError:
        return dict(LANGUAGE_SKILLS_DEFAULT)


def dump_settings(s: Settings) -> dict[str, Any]:
    return {
        "mode": s.mode.value,
        "capabilities": sorted(c.value for c in s.capabilities),
        "thresholds": {k: s.threshold(k) for k in DEFAULT_THRESHOLDS},
        "channels": sorted(c.value for c in s.channels),
        "send_history": s.send_history,
        "store_summary": s.store_summary,
        "retention_days": s.retention_days,
        "debounce_seconds": s.debounce_seconds,
        "max_runs_per_ticket_day": s.max_runs_per_ticket_day,
        "retriage_on_reply": s.retriage_on_reply,
        "rules_in_suggest": s.rules_in_suggest,
        "observe_visible_to_agents": s.observe_visible_to_agents,
        "retriage_on_reopen": s.retriage_on_reopen,
        "escalation_notify": s.escalation_notify,
        "escalation_keywords": {k: list(v) for k, v in s.escalation_keywords.items()},
        "language_skills": dict(s.language_skills),
        "auto_translate": s.auto_translate,
        "learn_from_corrections": s.learn_from_corrections,
        "similar_index": s.similar_index,
        "agent_suggestions": s.agent_suggestions,
    }


_BOOLS = (
    "send_history", "store_summary", "retriage_on_reply", "rules_in_suggest",
    "observe_visible_to_agents", "retriage_on_reopen", "escalation_notify", "auto_translate",
    "learn_from_corrections", "similar_index", "agent_suggestions",
)  # fmt: skip
_INTS = {
    "retention_days": (30, 730),
    "debounce_seconds": (0, 600),
    "max_runs_per_ticket_day": (1, 50),
}


def change_settings(current: Settings, body: Mapping[str, Any], *, automatic_allowed: bool) -> (
    Settings
):  # fmt: skip
    """`current` with the keys `body` has, checked; TriageError says what is wrong."""
    known = set(dump_settings(current))
    unknown = sorted(set(body) - known)
    if unknown:
        raise TriageError(f"Unknown setting: {', '.join(unknown)}.")
    out = dump_settings(current)
    if "mode" in body:
        try:
            mode = Mode(str(body["mode"]))
        except ValueError:
            raise TriageError("`mode` is off, observe, suggest or automatic.") from None
        if mode is Mode.automatic and not automatic_allowed:
            raise TriageError(
                "Automatic is not enabled on this server yet: it stays off until the AI "
                "Triage release checks are met. Use Suggest."
            )
        out["mode"] = mode.value
    if "capabilities" in body:
        raw = body["capabilities"]
        if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
            raise TriageError("`capabilities` is a list of names.")
        bad = sorted(set(raw) - {c.value for c in Capability})
        if bad:
            raise TriageError(f"Unknown capability: {', '.join(bad)}.")
        out["capabilities"] = sorted(set(raw))
    if "channels" in body:
        raw = body["channels"]
        if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
            raise TriageError("`channels` is a list of channels.")
        bad = sorted(set(raw) - {c.value for c in Channel})
        if bad:
            raise TriageError(f"Unknown channel: {', '.join(bad)}.")
        out["channels"] = sorted(set(raw))
    if "thresholds" in body:
        raw = body["thresholds"]
        if not isinstance(raw, dict):
            raise TriageError("`thresholds` is an object of capability: number.")
        merged = dict(out["thresholds"])
        for key, value in raw.items():
            if key not in DEFAULT_THRESHOLDS:
                raise TriageError(f"No threshold for {key}.")
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise TriageError(f"The {key} threshold is a number.")
            if not THRESHOLD_MIN <= float(value) <= THRESHOLD_MAX:
                raise TriageError(
                    f"The {key} threshold is between {THRESHOLD_MIN} and {THRESHOLD_MAX}."
                )
            merged[key] = round(float(value), 2)
        out["thresholds"] = merged
    for key in _BOOLS:
        if key in body:
            if not isinstance(body[key], bool):
                raise TriageError(f"`{key}` is true or false.")
            out[key] = body[key]
    for key, (low, high) in _INTS.items():
        if key in body:
            value = body[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise TriageError(f"`{key}` is a whole number from {low} to {high}.")
            out[key] = value
    if "escalation_keywords" in body:
        try:
            out["escalation_keywords"] = sig.check_keywords(body["escalation_keywords"])
        except ValueError as exc:
            raise TriageError(str(exc)) from None
    if "language_skills" in body:
        out["language_skills"] = check_language_skills(body["language_skills"])
    return parse_settings(out)


# Intents


@dataclass(frozen=True)
class Intent:
    key: str
    label: str
    description: str = ""
    category: str | None = None
    required_info: tuple[str, ...] = ()  # C17


def check_intent(body: Mapping[str, Any], *, partial: bool = False) -> dict[str, Any]:
    """The columns to save from a create (all required keys) or a change (`partial`)."""
    out: dict[str, Any] = {}
    if "key" in body or not partial:
        key = body.get("key")
        if not isinstance(key, str) or not INTENT_KEY.match(key):
            raise TriageError("`key` is 2-40 of a-z, 0-9 and _ (e.g. refund_request).")
        out["key"] = key
    if "label" in body or not partial:
        label = body.get("label")
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 60:
            raise TriageError("`label` is 1-60 characters.")
        out["label"] = label.strip()
    if "description" in body:
        desc = body.get("description") or ""
        if not isinstance(desc, str) or len(desc) > 300:
            raise TriageError("`description` is at most 300 characters.")
        out["description"] = desc.strip()
    if "category" in body:
        cat = body.get("category")
        if cat is not None and (not isinstance(cat, str) or not 1 <= len(cat.strip()) <= 80):
            raise TriageError("`category` is a topic name (1-80 characters) or null.")
        out["category"] = cat.strip() if isinstance(cat, str) else None
    if "active" in body:
        if not isinstance(body["active"], bool):
            raise TriageError("`active` is true or false.")
        out["active"] = body["active"]
    if "position" in body:
        pos = body["position"]
        if isinstance(pos, bool) or not isinstance(pos, int) or not 0 <= pos <= 10_000:
            raise TriageError("`position` is a whole number from 0 to 10000.")
        out["position"] = pos
    if "required_info" in body:
        try:
            out["required_info"] = sig.check_required_info(body.get("required_info"))
        except ValueError as exc:
            raise TriageError(str(exc)) from None
    return out


# The request


@dataclass(frozen=True)
class Message:
    id: str
    author: str  # customer | agent (an agent's words, never their name) | system
    at: datetime
    text: str


@dataclass(frozen=True)
class Offer:
    intents: Sequence[Intent] = ()
    categories: Sequence[str] = ()
    types: Mapping[str, str] = field(default_factory=dict)  # id -> name
    type_descriptions: Mapping[str, str] = field(default_factory=dict)
    teams: Mapping[str, str] = field(default_factory=dict)  # id -> name
    team_descriptions: Mapping[str, str] = field(default_factory=dict)
    tags: Sequence[str] = ()
    fields: Sequence[sig.OfferedField] = ()  # C14: the type's empty, opted-in fields
    skills: Sequence[str] = ()  # C19: the workspace's agent skills (never agents)
    macros: Sequence[assist_rules.OfferedMacro] = ()  # C28/C30: names, never a reply's words
    articles: Sequence[assist_rules.OfferedArticle] = ()  # C31: published articles only

    def intent_keys(self) -> frozenset[str]:
        return frozenset(i.key for i in self.intents)

    def required_info(self, intent: str | None) -> tuple[str, ...]:
        found = next((i for i in self.intents if i.key == intent), None)
        return found.required_info if found is not None else ()


def want(settings: Settings) -> list[str]:
    return sorted(c.value for c in settings.capabilities)


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def request_body(
    *,
    ticket_ref: str,
    channel: str,
    subject: str,
    created_at: datetime,
    trigger: Trigger,
    status: str,
    current: Mapping[str, Any],
    messages: Sequence[Message],
    offer: Offer,
    settings: Settings,
    customer: Mapping[str, Any] | None,
    previous: Mapping[str, Any] | None = None,
    examples: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The contract v1.2 request (1.0 plus the Phase 2 offer and `examples`, plus the Phase 3
    macros, articles and lists). Messages
    oldest first, the newest kept when there are too many; card numbers and other
    sensitive values removed; ids
    are opaque refs only."""
    kept = list(messages)[-MESSAGES_MAX:]
    secrets = sig.secrets_in([subject, *(m.text for m in messages)])
    return {
        "contract_version": CONTRACT_VERSION,
        "ticket": {
            "ref": ticket_ref,
            "channel": channel,
            "subject": sig.outbound(subject, secrets)[:300],
            "created_at": created_at.isoformat(),
            "trigger": trigger.value,
            "status": status,
            "current": dict(current),
            "messages": [
                {
                    "id": m.id,
                    "author": m.author,
                    "at": m.at.isoformat(),
                    "text": sig.outbound(m.text, secrets)[:MESSAGE_CHARS],
                }
                for m in kept
            ],
            "previous": dict(previous or {"intent": None, "sentiment": None}),
        },
        **({"customer": dict(customer)} if customer is not None and settings.send_history else {}),
        "offer": {
            "intents": [
                {
                    "key": i.key,
                    "label": i.label,
                    "description": i.description,
                    "category": i.category,
                    **({"required_info": list(i.required_info)} if i.required_info else {}),
                }
                for i in list(offer.intents)[:INTENTS_MAX]
            ],
            "categories": [{"key": c, "label": c} for c in offer.categories],
            "types": [
                {"id": k, "name": v, "description": offer.type_descriptions.get(k, "")}
                for k, v in list(offer.types.items())[:TYPES_MAX]
            ],
            "teams": [
                {"id": k, "name": v, "description": offer.team_descriptions.get(k, "")}
                for k, v in list(offer.teams.items())[:TEAMS_MAX]
            ],
            "tags": list(offer.tags)[:TAGS_OFFERED_MAX],
            "languages": "iso639-1",
            "entity_kinds": list(ENTITY_KINDS),
            "emotions": list(EMOTIONS),
            "urgencies": [p.value for p in Priority],
            **_offer_v11(offer, settings),
            **assist_rules.offer_v12(want(settings), offer.macros, offer.articles),
        },
        "want": want(settings),
        "examples": [dict(e) for e in examples][:EXAMPLES_MAX],
        "options": {"max_tags": TAGS_ANSWER_MAX},
    }


EXAMPLES_MAX = 10


def _offer_v11(offer: Offer, settings: Settings) -> dict[str, Any]:
    """The Phase 2 lists, only for what is asked."""
    caps = settings.capabilities
    out: dict[str, Any] = {}
    if Capability.fields in caps and offer.fields:
        out["fields"] = [
            {"key": f.key, "label": f.label, "kind": f.kind,
             **({"options": list(f.options)} if f.options else {})}
            for f in list(offer.fields)[: sig.FIELDS_OFFERED_MAX]
        ]  # fmt: skip
    if Capability.required_skills in caps and offer.skills:
        out["skills"] = list(offer.skills)[: sig.SKILLS_OFFERED_MAX]
    if Capability.escalation in caps:
        out["escalation_reasons"] = list(sig.ESCALATION_REASONS)
    if Capability.spam in caps:
        out["spam_kinds"] = list(sig.SPAM_KINDS)
    if Capability.complexity in caps:
        out["complexity"] = list(sig.COMPLEXITY)
    if Capability.sensitive in caps:
        out["sensitive_kinds"] = list(sig.SENSITIVE_KINDS)
    return out


def input_hash(body: Mapping[str, Any]) -> str:
    """sha256 of the request: what was asked is provable without storing the text."""
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def customer_text(messages: Iterable[Message], subject: str) -> str:
    """What evidence and entities must be quoted from: the subject and customer words."""
    return " ".join([subject, *(m.text for m in messages if m.author == "customer")])


# Validating the answer


@dataclass(frozen=True)
class Prediction:
    value: str
    confidence: float
    reason: str | None = None
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class Entity:
    kind: str
    value: str
    confidence: float


@dataclass
class Validated:
    """What survived the checks; `dropped` names what did not (for the run's record)."""

    values: dict[str, Prediction] = field(default_factory=dict)
    tags: list[Prediction] = field(default_factory=list)
    entities: list[Entity] = field(default_factory=list)
    emotion_intensity: float | None = None
    no_reply_kind: str | None = None
    history_signals: dict[str, Any] | None = None
    signals: sig.Signals = field(default_factory=sig.Signals)  # Phase 2
    assist: assist_rules.Assist = field(default_factory=assist_rules.Assist)  # Phase 3
    dropped: list[str] = field(default_factory=list)

    def empty(self) -> bool:
        return not (
            self.values or self.tags or self.entities or self.history_signals
            or not self.signals.empty() or not self.assist.empty()
        )  # fmt: skip


_SPACE = re.compile(r"\s+")


def normal(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


def _confidence(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    value = float(raw)
    return value if 0.0 <= value <= 1.0 else None


def _reason(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    return clip(redact(_SPACE.sub(" ", raw))[0], REASON_MAX)


def _evidence(raw: Any, source: str) -> tuple[str, ...]:
    """Quotes that really are in the customer's words (after normalising spaces/case)."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return ()
    kept: list[str] = []
    for quote in raw[: EVIDENCE_MAX * 2]:
        if not isinstance(quote, str):
            continue
        q = normal(quote)
        if 2 <= len(q) <= QUOTE_MAX and q in source and quote.strip() not in kept:
            kept.append(_SPACE.sub(" ", quote).strip())
        if len(kept) == EVIDENCE_MAX:
            break
    return tuple(kept)


def _pred(raw: Any, source: str) -> tuple[Any, float, str | None, tuple[str, ...]] | None:
    if not isinstance(raw, dict):
        return None
    confidence = _confidence(raw.get("confidence"))
    if confidence is None or "value" not in raw:
        return None
    return raw["value"], confidence, _reason(raw.get("reason")), _evidence(raw.get("evidence"),
                                                                           source)  # fmt: skip


def validate(
    data: Any, offer: Offer, wanted: Iterable[str], *, source_text: str,
    message_ids: Iterable[str] = (),
) -> Validated:  # fmt: skip
    """Cevanos's `data`, field by field (see module doc). Fields not asked for are ignored."""
    out = Validated()
    if not isinstance(data, dict):
        out.dropped.append("data")
        return out
    asked = set(wanted)
    source = normal(source_text)

    def keep(name: str, value: str, found: tuple[Any, float, str | None, tuple[str, ...]]) -> None:
        out.values[name] = Prediction(value, found[1], found[2], found[3])

    def check(name: str, allowed: Iterable[str] | None, *, pattern: re.Pattern[str] | None = None,
              field_name: str | None = None) -> None:  # fmt: skip
        key = field_name or name
        if name not in asked or data.get(key) is None:
            return
        found = _pred(data.get(key), source)
        if found is None or not isinstance(found[0], str):
            out.dropped.append(key)
            return
        value = found[0].strip()
        if allowed is not None and value not in set(allowed):
            out.dropped.append(key)
            return
        if pattern is not None and not pattern.match(value):
            out.dropped.append(key)
            return
        keep(key, value, found)

    check("intent", offer.intent_keys())
    check("category", offer.categories)
    check("urgency", [p.value for p in Priority])
    check("sentiment", [s.value for s in Sentiment])
    check("emotion", EMOTIONS)
    check("language", None, pattern=LANGUAGE)
    check("type", offer.types)
    check("team", offer.teams)
    if "emotion" in out.values:
        raw = data.get("emotion")
        intensity = _confidence(raw.get("intensity")) if isinstance(raw, dict) else None
        out.emotion_intensity = round(intensity, 2) if intensity is not None else None
    if "summary" in asked and data.get("summary") is not None:
        found = _pred(data.get("summary"), source)
        if found is None or not isinstance(found[0], str) or not found[0].strip():
            out.dropped.append("summary")
        else:
            text = clip(redact(_SPACE.sub(" ", found[0]))[0], SUMMARY_MAX)
            out.values["summary"] = Prediction(text, found[1], None, ())
    if "tags" in asked and data.get("tags") is not None:
        raw_tags = data.get("tags")
        if not isinstance(raw_tags, list):
            out.dropped.append("tags")
        else:
            offered = set(offer.tags)
            seen: set[str] = set()
            for item in raw_tags[: TAGS_ANSWER_MAX * 2]:
                found = _pred(item, source)
                value = found[0] if found is not None else None
                if found is None or not isinstance(value, str) or value not in offered:
                    out.dropped.append("tags")
                    continue
                if value in seen:
                    continue
                seen.add(value)
                out.tags.append(Prediction(value, found[1], found[2], found[3]))
                if len(out.tags) == TAGS_ANSWER_MAX:
                    break
    if "entities" in asked and data.get("entities") is not None:
        raw_entities = data.get("entities")
        if not isinstance(raw_entities, list):
            out.dropped.append("entities")
        else:
            for item in raw_entities[: ENTITIES_MAX * 2]:
                ok = isinstance(item, dict)
                kind = item.get("kind") if ok else None
                value = item.get("value") if ok else None
                confidence = _confidence(item.get("confidence")) if ok else None
                if (
                    kind not in ENTITY_KINDS
                    or not isinstance(value, str)
                    or not 1 <= len(value.strip()) <= ENTITY_VALUE_MAX
                    or confidence is None
                    or normal(value) not in source  # never invented: it is in their words
                    or redact(value)[1]  # a card number is never an entity
                ):
                    out.dropped.append("entities")
                    continue
                entity = Entity(str(kind), value.strip(), confidence)
                if entity not in out.entities:
                    out.entities.append(entity)
                if len(out.entities) == ENTITIES_MAX:
                    break
    if "no_reply_needed" in asked and data.get("no_reply_needed") is not None:
        found = _pred(data.get("no_reply_needed"), source)
        if found is None or not isinstance(found[0], bool):
            out.dropped.append("no_reply_needed")
        else:
            raw = data.get("no_reply_needed")
            kind = raw.get("kind") if isinstance(raw, dict) else None
            out.no_reply_kind = kind if kind in NO_REPLY_KINDS else None
            keep("no_reply_needed", "true" if found[0] else "false", found)
    if "history_signals" in asked and data.get("history_signals") is not None:
        raw = data.get("history_signals")
        confidence = _confidence(raw.get("confidence")) if isinstance(raw, dict) else None
        repeat = raw.get("repeat_issue") if isinstance(raw, dict) else None
        if confidence is None or not isinstance(repeat, bool):
            out.dropped.append("history_signals")
        else:
            out.history_signals = {"repeat_issue": repeat, "confidence": confidence}
    _validate_v11(data, offer, asked, source, list(message_ids), out)
    out.assist, dropped = assist_rules.validate_v12(data, asked, offer.macros, offer.articles)
    out.dropped.extend(dropped)
    out.dropped = sorted(set(out.dropped))
    return out


def _validate_v11(
    data: Mapping[str, Any], offer: Offer, asked: set[str], source: str,
    message_ids: list[str], out: Validated,
) -> None:  # fmt: skip
    """The contract v1.1 blocks (Phase 2), each only when asked for."""
    s = out.signals
    if "fields" in asked:
        s.fields, bad = sig.check_fields(data.get("fields"), offer.fields, source)
        if bad:
            out.dropped.append("fields")
    if "escalation" in asked:
        s.escalation, bad = sig.check_escalation(data.get("escalation"), source)
        if bad:
            out.dropped.append("escalation")
    if "spam" in asked:
        s.spam, bad = sig.check_spam(data.get("spam"))
        if bad:
            out.dropped.append("spam")
    if "missing_info" in asked:
        s.missing, bad = sig.check_missing(data.get("missing_info"))
        if bad:
            out.dropped.append("missing_info")
    if "complexity" in asked:
        s.complexity, bad = sig.check_complexity(data.get("complexity"))
        if bad:
            out.dropped.append("complexity")
    if "required_skills" in asked:
        s.skills, bad = sig.check_skills(data.get("required_skills"), offer.skills)
        if bad:
            out.dropped.append("required_skills")
    if "sensitive" in asked:
        s.sensitive, bad = sig.check_sensitive(data.get("sensitive"), message_ids)
        if bad:
            out.dropped.append("sensitive")


# C13: CeDesk's own floor for "no reply needed"

_QUESTION = re.compile("[?\u00bf\u061f\uff1f]")
_PROBLEM = re.compile(
    r"(?i)\b(but|however|still|not|never|no|missing|yet|again|wrong|broken|refund|issue|"
    r"problem|help|when|where|why|how|can you|could you|please|nahi|nahin|lekin|pero|todav[ií]a|"
    r"mais|encore|aber|noch)\b|n't\b"
)
_NO_REPLY_MAX = 200


def no_reply_check(newest_customer_text: str) -> str | None:
    """Why the newest message needs a reply whatever the AI said (None: the AI may say no
    reply is needed). Language-light on purpose: it only ever makes the answer safer."""
    text = newest_customer_text.strip()
    if not text:
        return None
    if len(text) > _NO_REPLY_MAX:
        return "the message is long"
    if _QUESTION.search(text):
        return "the message asks a question"
    if _PROBLEM.search(text):
        return "the message mentions a problem or a request"
    return None


# Precedence and what a run may do


class Source(StrEnum):
    person = "person"
    rule = "rule"
    ai = "ai"
    routing = "routing"
    keywords = "keywords"


TRACKED = ("priority", "team_id", "type_id", "assignee_id", "status", "topic", "language",
           "ai_intent", "ai_urgency", "emotion", "sentiment", "complexity", "escalation",
           "spam")  # fmt: skip


def source_of(set_by: Mapping[str, Any] | None, field_name: str) -> str | None:
    entry = (set_by or {}).get(field_name)
    return str(entry.get("src")) if isinstance(entry, dict) and entry.get("src") else None


def person_set(set_by: Mapping[str, Any] | None, field_name: str) -> bool:
    return source_of(set_by, field_name) == Source.person.value


def removed_tags(set_by: Mapping[str, Any] | None) -> frozenset[str]:
    raw = (set_by or {}).get("tags_removed")
    return frozenset(t for t in raw if isinstance(t, str)) if isinstance(raw, list) else frozenset()


def marks(
    fields: Iterable[str], src: Source, at: datetime, *, by: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:  # fmt: skip
    """The `set_by` entries for these fields."""
    entry: dict[str, Any] = {"src": src.value, "at": at.isoformat()}
    if by is not None:
        entry["by"] = by
    entry.update(extra or {})
    return {f: dict(entry) for f in fields if f in TRACKED}


def is_raise(current: str, proposed: str) -> bool:
    return _ORDER[Priority(proposed)] > _ORDER[Priority(current)]


def is_lower(current: str, proposed: str) -> bool:
    return _ORDER[Priority(proposed)] < _ORDER[Priority(current)]


@dataclass(frozen=True)
class TicketNow:
    """The ticket as the apply step sees it, under its row lock."""

    status: str
    priority: str
    team_id: str | None
    type_id: str | None
    assignee_id: str | None
    tags: tuple[str, ...]
    topic: str | None
    sentiment: str | None
    language: str | None
    set_by: Mapping[str, Any]
    agent_replied: bool
    merged: bool = False
    fields: Mapping[str, Any] = field(default_factory=dict)  # custom field values (C14)


@dataclass(frozen=True)
class Proposal:
    """An action for autonomy (`kind` as in domain/ai_log.Kind)."""

    kind: str
    changes: dict[str, Any]
    confidence: float
    reason: str
    cap: str  # the highest level allowed for it in this run: suggest | ask_first | automatic


@dataclass
class Plan:
    data: dict[str, Any] = field(default_factory=dict)  # hd_ticket columns to write now
    data_marks: list[str] = field(default_factory=list)  # set_by entries (src ai)
    proposals: list[Proposal] = field(default_factory=list)
    kept: dict[str, str] = field(default_factory=dict)  # field -> why AI left it alone


_CAPS = ("suggest", "ask_first", "automatic")


def _cap(*caps: str) -> str:
    return min(caps, key=_CAPS.index)


def mode_cap(mode: Mode) -> str:
    """Suggest mode: proposals wait for a person (Suggest / Ask first only)."""
    return "automatic" if mode is Mode.automatic else "ask_first"


def decide(
    v: Validated,
    now: TicketNow,
    settings: Settings,
    mode: Mode,
    *,
    rule_changed: frozenset[str] = frozenset(),
    previous: Mapping[str, Any] | None = None,
) -> Plan:
    """What a fresh (not stale) run may do. Observe: nothing. Data fields (intent,
    category, urgency, sentiment, emotion, language) are written when confident enough and
    not set by a person; action kinds (priority, team, type, tags) become autonomy
    proposals, each capped by the mode, the confidence and the precedence rules."""
    plan = Plan()
    if mode in (Mode.off, Mode.observe) or now.merged:
        return plan
    t = settings.threshold

    def confident(name: str) -> Prediction | None:
        p = v.values.get(name)
        return p if p is not None and p.confidence >= t(name) else None

    def mine(column: str) -> bool:
        """A person corrected this one (feedback): AI never writes over it."""
        if person_set(now.set_by, column):
            plan.kept[column] = "set by a person"
            return True
        return False

    old = previous or {}
    old_conf = old.get("confidences") or {}

    def flapping(name: str, column: str, p: Prediction) -> bool:
        """C18: a different value must beat the stored one clearly (anti-flapping)."""
        if sig.keeps_previous(
            new_value=p.value, new_confidence=p.confidence, old_value=old.get(name),
            old_confidence=old_conf.get(name), threshold=t(name),
        ):  # fmt: skip
            plan.kept[column] = "kept: the new value was not clearly more likely"
            return True
        return False

    if (
        (p := confident("intent")) is not None
        and not mine("ai_intent")
        and not flapping("intent", "ai_intent", p)
    ):
        plan.data["ai_intent"] = p.value
    if (
        (p := confident("urgency")) is not None
        and not mine("ai_urgency")
        and not flapping("urgency", "ai_urgency", p)
    ):
        plan.data["ai_urgency"] = p.value
    if (p := confident("emotion")) is not None and not mine("emotion"):
        plan.data["emotion"] = p.value
        plan.data["emotion_intensity"] = v.emotion_intensity
    if (
        (p := confident("sentiment")) is not None
        and not mine("sentiment")
        and not flapping("sentiment", "sentiment", p)
    ):
        plan.data["sentiment"] = p.value
        plan.data["sentiment_by_cevanos"] = True  # keyword triage leaves it alone from now on
    for name, column in (("category", "topic"), ("language", "language")):
        p = confident(name)
        if p is None:
            continue
        if person_set(now.set_by, column):
            plan.kept[column] = "set by a person"
            continue
        if getattr(now, column) != p.value:
            plan.data[column] = p.value
            plan.data_marks.append(column)

    base = mode_cap(mode)
    if now.agent_replied:  # a person is on it: AI only suggests for this run (plan 10.3)
        base = _cap(base, "suggest")
    if now.status == "resolved":
        return plan  # resolved by a person: data only, no actions

    def gate(name: str, column: str) -> Prediction | None:
        p = v.values.get(name)
        if p is None or p.confidence < SUGGEST_FLOOR:
            return None
        if person_set(now.set_by, column):
            plan.kept[column] = "set by a person"
            return None
        if column in rule_changed:
            plan.kept[column] = "set by a rule"
            return None
        return p

    def level(p: Prediction, name: str) -> str:
        return base if p.confidence >= t(name) else "suggest"

    if (p := gate("urgency", "priority")) is not None and p.value != now.priority:
        cap = level(p, "urgency")
        if is_lower(now.priority, p.value):
            cap = "suggest"  # lowering priority is never automatic
        plan.proposals.append(Proposal("priority", {"priority": p.value}, p.confidence,
                                       p.reason or "AI Triage urgency", cap))  # fmt: skip
    if (p := gate("type", "type_id")) is not None and p.value != now.type_id:
        cap = level(p, "type")
        if now.type_id is not None:
            cap = "suggest"  # an existing type is only replaced by a person
        plan.proposals.append(Proposal("type", {"type_id": p.value}, p.confidence,
                                       p.reason or "AI Triage type", cap))  # fmt: skip
    if (p := gate("team", "team_id")) is not None and p.value != now.team_id:
        cap = level(p, "team")
        if person_set(now.set_by, "assignee_id"):
            cap = "suggest"  # a person chose the assignee: AI never re-routes it
        plan.proposals.append(Proposal("route", {"team_id": p.value}, p.confidence,
                                       p.reason or "AI Triage team", cap))  # fmt: skip
    gone = removed_tags(now.set_by)
    adds = [
        p for p in v.tags
        if p.confidence >= SUGGEST_FLOOR and p.value not in now.tags and p.value not in gone
    ]  # fmt: skip
    if adds:
        lowest = min(p.confidence for p in adds)
        cap = base if lowest >= t("tags") else "suggest"
        plan.proposals.append(Proposal("tag", {"add_tags": [p.value for p in adds]}, lowest,
                                       "AI Triage tags", cap))  # fmt: skip
    if any(p.value in gone for p in v.tags):
        plan.kept["tags"] = "removed by a person"
    cx = v.signals.complexity
    if cx is not None and cx[1] >= t("complexity") and not mine("complexity"):
        if not flapping("complexity", "complexity", Prediction(cx[0], cx[1])):
            plan.data["complexity"] = cx[0]
            plan.data_marks.append("complexity")
    _fields_proposal(v, now, settings, base, plan)
    return plan


def _fields_proposal(v: Validated, now: TicketNow, settings: Settings, base: str,
                     plan: Plan) -> None:  # fmt: skip
    """C14: only empty fields (never overwritten); Automatic only at the fields threshold
    with evidence for text and number values, else a suggestion."""
    fills = {
        key: p for key, p in v.signals.fields.items()
        if p.confidence >= SUGGEST_FLOOR and now.fields.get(key) in (None, "", [])
    }  # fmt: skip
    if not fills:
        return
    lowest = min(p.confidence for p in fills.values())
    proven = all(p.proven for p in fills.values())
    cap = base if lowest >= settings.threshold("fields") and proven else "suggest"
    if person_set(now.set_by, "fields"):
        plan.kept["fields"] = "set by a person"
        return
    plan.proposals.append(Proposal("fields", {"fields": {k: p.value for k, p in fills.items()}},
                                   lowest, "AI Triage custom fields", cap))  # fmt: skip


def changed(new: Mapping[str, Any], previous: Mapping[str, Any] | None) -> list[str]:
    """Fields whose value differs from the previous stored run (C-change detection)."""
    if previous is None:
        return sorted(k for k, value in new.items() if value is not None)
    return sorted(k for k, value in new.items() if value != previous.get(k))


def is_stale(input_message_id: str | None, newest_customer_message_id: str | None) -> bool:
    """A newer customer message arrived after the run was sent."""
    return newest_customer_message_id is not None and newest_customer_message_id != (
        input_message_id
    )
