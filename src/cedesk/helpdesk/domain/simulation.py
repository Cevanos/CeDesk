"""Test autonomy before switching it on (AI-native plan Feature W2). Pure.

History mode only (decision D10): the AI actions already stored (`hd_ai_action`, which
the drafts of Feature 2 log too) are run again through `autonomy.decide` with the proposed
settings. No Cevanos call, no credits, nothing changed or sent.

For each stored action:
- `blocked`: the safety checks stopped it then; they would again, whatever the level.
- `skipped`: its ticket is gone, so its facts can't be read.
- else `would_execute`, `would_ask`, `would_suggest` or `would_off`: the level `decide`
  gives it now, with the ticket's facts as they are today and the hour it was proposed.
- `later_edited`, `later_rejected`, `later_undone` count the would-execute ones a person
  later changed: edited before sending, rejected, or undid. "With Tags on Automatic it
  would have made 212 changes; people later changed 9 of them."
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from cedesk.helpdesk.domain import autonomy as rules
from cedesk.helpdesk.domain import guardrails as g
from cedesk.helpdesk.domain.ai_log import Kind

DAYS_DEFAULT = 7
DAYS_MAX = 30
PAGE = 500
SAMPLES_MAX = 200
LEASE_SECONDS = 120
KEEP_DAYS = 30

WOULD = {
    rules.Level.off: "would_off",
    rules.Level.suggest: "would_suggest",
    rules.Level.ask_first: "would_ask",
    rules.Level.automatic: "would_execute",
}
LATER = {"edited": "later_edited", "rejected": "later_rejected", "undone": "later_undone"}
COUNTERS = (
    "checked", "blocked", "skipped", *WOULD.values(), *LATER.values(),
)  # fmt: skip


class BadSimulation(ValueError):
    pass


@dataclass(frozen=True)
class KindSetting:
    level: rules.Level
    limits: rules.Limits


Settings = dict[Kind, KindSetting]


def check_days(days: int) -> int:
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= DAYS_MAX:
        raise BadSimulation(f"`days`: 1 to {DAYS_MAX}.")
    return days


def parse_proposed(raw: Mapping[str, Any]) -> Settings:
    """`{"tag": {"level": "automatic", "limits": {...}}, ...}`: at least one kind."""
    if not isinstance(raw, Mapping) or not raw:
        raise BadSimulation('`settings`: at least one kind, e.g. {"tag": {"level": ...}}.')
    out: Settings = {}
    for name, value in raw.items():
        try:
            kind = Kind(name)
        except ValueError:
            raise BadSimulation(f"No such kind of AI action: {name}.") from None
        if not isinstance(value, Mapping) or "level" not in value:
            raise BadSimulation(f'`settings.{name}`: {{"level": ..., "limits": {{...}}}}.')
        try:
            level = rules.Level.of(str(value["level"]))
            rules.check_level(kind, level)
            limits = rules.parse_limits(value.get("limits"))
        except rules.BadAutonomy as exc:
            raise BadSimulation(f"`settings.{name}`: {exc}") from None
        out[kind] = KindSetting(level, limits)
    return out


def dump(settings: Settings) -> dict[str, Any]:
    return {
        kind.value: {"level": s.level.name, "limits": rules.dump_limits(s.limits)}
        for kind, s in sorted(settings.items(), key=lambda item: item[0].value)
    }


def load(stored: Mapping[str, Any]) -> Settings:
    out: Settings = {}
    for name, value in stored.items():
        try:
            kind = Kind(name)
        except ValueError:
            continue  # a kind this version no longer has
        out[kind] = KindSetting(rules.Level[value["level"]], rules.parse_limits(value["limits"]))
    return out


def _amount(proposed: Mapping[str, Any] | None) -> tuple[Decimal | None, str | None]:
    if not proposed or proposed.get("amount") is None:
        return None, None
    try:
        return Decimal(str(proposed["amount"])), str(proposed.get("currency") or "")
    except InvalidOperation:
        return None, None


@dataclass(frozen=True)
class Stored:
    """One stored AI action and its ticket's facts (None: the ticket is gone)."""

    id: UUID
    kind: str
    state: str
    autonomy: str | None
    confidence: float | None
    proposed: Mapping[str, Any] | None
    outcome: str | None
    created_at: datetime
    ticket_id: UUID | None
    number: int | None
    facts: rules.Facts | None


@dataclass
class Tally:
    counters: dict[str, Any] = field(default_factory=dict)
    samples: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def of(cls, counters: Mapping[str, Any], samples: list[dict[str, Any]]) -> "Tally":
        found: dict[str, Any] = {name: int(counters.get(name, 0)) for name in COUNTERS}
        found["by_kind"] = {k: dict(v) for k, v in dict(counters.get("by_kind") or {}).items()}
        return cls(found, list(samples))

    def add(self, name: str, kind: str | None = None) -> None:
        self.counters[name] = int(self.counters.get(name, 0)) + 1
        if kind is not None:
            per = self.counters.setdefault("by_kind", {}).setdefault(kind, {})
            per[name] = int(per.get(name, 0)) + 1


def later(action: Stored) -> str | None:
    """What a person did with it afterwards: edited, rejected or undone (else None)."""
    if action.state == "undone":
        return "undone"
    if action.outcome in ("edited", "rejected"):
        return action.outcome
    return None


def try_one(action: Stored, settings: Settings, rails: g.Guardrails, tally: Tally) -> None:
    tally.add("checked")
    try:
        kind = Kind(action.kind)
    except ValueError:
        tally.add("skipped")
        return
    if action.state == "blocked":
        tally.add("blocked", kind.value)
        return
    if action.facts is None:
        tally.add("skipped", kind.value)
        return
    setting = settings.get(kind, KindSetting(rules.DEFAULT, rules.Limits()))
    amount, currency = _amount(action.proposed)
    facts = rules.Facts(
        vip=action.facts.vip, sentiment=action.facts.sentiment,
        first_contact=action.facts.first_contact, reopen_count=action.facts.reopen_count,
        team_id=action.facts.team_id, hour=action.created_at.hour,
    )  # fmt: skip
    decision = rules.decide(
        kind, setting.level, setting.limits, rails, facts,
        rules.Proposal(confidence=float(action.confidence or 0), amount=amount,
                       currency=currency),
    )  # fmt: skip
    would = WOULD[decision.level]
    tally.add(would, kind.value)
    changed = later(action) if decision.level is rules.Level.automatic else None
    if changed is not None:
        tally.add(LATER[changed], kind.value)
    if decision.level >= rules.Level.ask_first and len(tally.samples) < SAMPLES_MAX:
        tally.samples.append({
            "action_id": str(action.id),
            "ticket_id": str(action.ticket_id) if action.ticket_id else None,
            "ticket_number": action.number,
            "kind": kind.value,
            "was": action.autonomy,
            "would": decision.level.name,
            "lowered": list(decision.reasons),
            "later": changed,
            "proposed_at": action.created_at.isoformat(),
        })  # fmt: skip
