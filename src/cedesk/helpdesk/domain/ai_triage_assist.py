"""AI Triage, Phase 3: what the agent could do next (contract v1.2). Pure, no database.

CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md C28-C31. Four answer blocks, each asked for only
when its capability is on, each checked here again whatever Cevanos says:

- `next_action` (C28): `{kind, macro_id?, steps[<=3], reason, confidence}`. `kind` is from
  NEXT_ACTION_KINDS; `macro_id` only with `apply_macro` and only an offered macro (else the
  block is dropped); steps are short plain sentences, redacted and clipped.
- `macro_suggestions` (C30): up to 3 `{value: macro id, confidence, reason?}` from the
  offered macros.
- `article_suggestions` (C31): up to 3 `{value: article id, confidence}` from the offered
  articles (published ones only: drafts are never offered).
- `ai_resolvable` (C29): `{value, blockers[], confidence}`. A ticket is *eligible* for an
  AI reply only when the value is true, no blocker is given and the confidence is at least
  RESOLVABLE_MIN (0.9) or the workspace's higher threshold. Anything else, a failure
  included, is "not eligible". It only ever makes autonomy stricter (`autonomy.py`).

What is offered: macro names with a description of their steps (never a reply's text),
published articles found by the customer's words (the draft-ahead search, reused), and
the closed lists. Agents and their data are never sent (R5).
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from cedesk.helpdesk.domain.redaction import redact

NEXT_ACTION_KINDS = ("ask_info", "apply_macro", "reply", "escalate", "wait", "resolve")
RESOLVABLE_BLOCKERS = (
    "needs_account_change", "needs_refund", "needs_investigation", "needs_human_judgement",
    "missing_info", "policy_exception", "upset_customer", "other",
)  # fmt: skip
RESOLVABLE_MIN = 0.9  # C29: never eligible below this, whatever the workspace sets
MACROS_OFFERED_MAX = 30
ARTICLES_OFFERED_MAX = 5
SUGGESTIONS_MAX = 3
STEPS_MAX = 3
STEP_MAX = 160
REASON_MAX = 200
EXCERPT_MAX = 400
DESCRIPTION_MAX = 160

_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class OfferedMacro:
    id: str
    name: str
    description: str


@dataclass(frozen=True)
class OfferedArticle:
    id: str
    title: str
    excerpt: str


@dataclass(frozen=True)
class Pick:
    value: str
    confidence: float
    reason: str | None = None

    def stored(self) -> dict[str, Any]:
        out: dict[str, Any] = {"value": self.value, "confidence": self.confidence}
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class NextAction:
    kind: str
    confidence: float
    macro_id: str | None = None
    steps: tuple[str, ...] = ()
    reason: str | None = None

    def stored(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "confidence": self.confidence,
                               "steps": list(self.steps)}  # fmt: skip
        if self.macro_id is not None:
            out["macro_id"] = self.macro_id
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class Resolvable:
    value: bool
    confidence: float
    blockers: tuple[str, ...] = ()

    def eligible(self, threshold: float) -> bool:
        return (
            self.value and not self.blockers
            and self.confidence >= max(RESOLVABLE_MIN, threshold)
        )  # fmt: skip

    def stored(self, threshold: float) -> dict[str, Any]:
        return {"value": self.value, "confidence": self.confidence,
                "blockers": list(self.blockers), "eligible": self.eligible(threshold)}  # fmt: skip


@dataclass
class Assist:
    """The v1.2 blocks that survived the checks."""

    next_action: NextAction | None = None
    macros: list[Pick] = field(default_factory=list)
    articles: list[Pick] = field(default_factory=list)
    resolvable: Resolvable | None = None

    def empty(self) -> bool:
        return (self.next_action is None and not self.macros and not self.articles
                and self.resolvable is None)  # fmt: skip


# What is offered


def _clean(text: str, limit: int) -> str:
    value = _SPACE.sub(" ", redact(text)[0]).strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


_STEP_WORDS = {
    "reply": "sends a reply",
    "note": "adds a private note",
    "set_type": "sets the type",
    "set_team": "moves it to a team",
}


def describe_macro(steps: Any) -> str:
    """What a macro does, from its stored steps, without the words of its reply or note:
    'sends a reply · adds tag refund · sets status resolved'."""
    parts: list[str] = []
    for step in steps if isinstance(steps, list) else ():
        if not isinstance(step, Mapping):
            continue
        kind = step.get("kind")
        if kind in _STEP_WORDS:
            parts.append(_STEP_WORDS[str(kind)])
        elif kind == "add_tag" and isinstance(step.get("tag"), str):
            parts.append(f"adds tag {step['tag']}")
        elif kind == "set_status" and isinstance(step.get("status"), str):
            parts.append(f"sets status {step['status']}")
        elif kind == "set_priority" and isinstance(step.get("priority"), str):
            parts.append(f"sets priority {step['priority']}")
    return _clean(" · ".join(parts) or "changes nothing", DESCRIPTION_MAX)


def offered_macros(rows: Iterable[Mapping[Any, Any]]) -> list[OfferedMacro]:
    return [
        OfferedMacro(str(r["id"]), _clean(str(r["name"]), 80), describe_macro(r["steps"]))
        for r in rows
    ][:MACROS_OFFERED_MAX]


def offered_articles(rows: Iterable[Mapping[Any, Any]]) -> list[OfferedArticle]:
    """Published articles only (the caller searches with status 'published'; a draft that
    slips through is still left out)."""
    return [
        OfferedArticle(
            str(r["id"]), _clean(str(r["title"]), 200), _clean(str(r["body"] or ""), EXCERPT_MAX)
        )
        for r in rows
        if r.get("status", "published") == "published"
    ][:ARTICLES_OFFERED_MAX]


def offer_v12(
    asked: Iterable[str], macros: Sequence[OfferedMacro], articles: Sequence[OfferedArticle]
) -> dict[str, Any]:
    """The Phase 3 lists, only for what is asked."""
    want = set(asked)
    out: dict[str, Any] = {}
    if want & {"next_action", "macro_suggestions"} and macros:
        out["macros"] = [{"id": m.id, "name": m.name, "description": m.description}
                         for m in macros[:MACROS_OFFERED_MAX]]  # fmt: skip
    if "next_action" in want:
        out["next_action_kinds"] = list(NEXT_ACTION_KINDS)
    if "article_suggestions" in want and articles:
        out["articles"] = [{"id": a.id, "title": a.title, "excerpt": a.excerpt}
                           for a in articles[:ARTICLES_OFFERED_MAX]]  # fmt: skip
    if "ai_resolvable" in want:
        out["resolvable_blockers"] = list(RESOLVABLE_BLOCKERS)
    return out


# The checks


def _unit(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    value = float(raw)
    return round(value, 4) if 0.0 <= value <= 1.0 else None


def _reason(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    return _clean(raw, REASON_MAX)


def check_next_action(raw: Any, macro_ids: Iterable[str]) -> tuple[NextAction | None, bool]:
    """(the action, whether something was dropped). An action naming a macro that was not
    offered is dropped whole: it would send the agent to the wrong macro."""
    if raw is None:
        return None, False
    if not isinstance(raw, Mapping):
        return None, True
    kind = raw.get("kind")
    confidence = _unit(raw.get("confidence"))
    if kind not in NEXT_ACTION_KINDS or confidence is None:
        return None, True
    macro_id: str | None = None
    if kind == "apply_macro":
        found = str(raw.get("macro_id") or "").strip().lower()
        offered = {m.lower(): m for m in macro_ids}
        if found not in offered:
            return None, True
        macro_id = offered[found]
    steps_raw = raw.get("steps") or []
    if not isinstance(steps_raw, list):
        return None, True
    steps = tuple(
        _clean(s, STEP_MAX) for s in steps_raw[: STEPS_MAX * 2] if isinstance(s, str) and s.strip()
    )[:STEPS_MAX]
    return NextAction(str(kind), confidence, macro_id, steps, _reason(raw.get("reason"))), False


def check_picks(raw: Any, allowed: Iterable[str]) -> tuple[list[Pick], bool]:
    """Up to SUGGESTIONS_MAX `{value, confidence, reason?}` from `allowed` (ids, matched
    without case), the first of each kept, best first."""
    if raw is None:
        return [], False
    if not isinstance(raw, list):
        return [], True
    offered = {a.lower(): a for a in allowed}
    kept: dict[str, Pick] = {}
    bad = False
    for item in raw[: SUGGESTIONS_MAX * 3]:
        if not isinstance(item, Mapping):
            bad = True
            continue
        value = str(item.get("value") or "").strip().lower()
        confidence = _unit(item.get("confidence"))
        if value not in offered or confidence is None:
            bad = True
            continue
        kept.setdefault(offered[value], Pick(offered[value], confidence,
                                             _reason(item.get("reason"))))  # fmt: skip
    picks = sorted(kept.values(), key=lambda p: -p.confidence)[:SUGGESTIONS_MAX]
    return picks, bad


def check_resolvable(raw: Any) -> tuple[Resolvable | None, bool]:
    if raw is None:
        return None, False
    if not isinstance(raw, Mapping) or not isinstance(raw.get("value"), bool):
        return None, True
    confidence = _unit(raw.get("confidence"))
    if confidence is None:
        return None, True
    blockers_raw = raw.get("blockers") or []
    if not isinstance(blockers_raw, list):
        return None, True
    blockers = tuple(dict.fromkeys(
        b for b in blockers_raw if isinstance(b, str) and b in RESOLVABLE_BLOCKERS
    ))  # fmt: skip
    if raw["value"] and len(blockers) < len(blockers_raw):
        blockers = (*blockers, "other")  # a blocker we don't know is still a blocker
    return Resolvable(bool(raw["value"]), confidence, blockers), False


def validate_v12(
    data: Mapping[str, Any], asked: set[str], macros: Sequence[OfferedMacro],
    articles: Sequence[OfferedArticle],
) -> tuple[Assist, list[str]]:  # fmt: skip
    """The contract v1.2 blocks, each only when asked for: (what survived, what was dropped)."""
    out = Assist()
    dropped: list[str] = []
    macro_ids = [m.id for m in macros]
    if "next_action" in asked:
        out.next_action, bad = check_next_action(data.get("next_action"), macro_ids)
        if bad:
            dropped.append("next_action")
    if "macro_suggestions" in asked:
        out.macros, bad = check_picks(data.get("macro_suggestions"), macro_ids)
        if bad:
            dropped.append("macro_suggestions")
    if "article_suggestions" in asked:
        out.articles, bad = check_picks(data.get("article_suggestions"), [a.id for a in articles])
        if bad:
            dropped.append("article_suggestions")
    if "ai_resolvable" in asked:
        out.resolvable, bad = check_resolvable(data.get("ai_resolvable"))
        if bad:
            dropped.append("ai_resolvable")
    return out, dropped


def shown(picks: Iterable[Mapping[str, Any]] | None, floor: float) -> list[dict[str, Any]]:
    """Stored picks an agent sees: at or above the display threshold."""
    return [dict(p) for p in picks or () if float(p.get("confidence") or 0) >= floor]


# What an agent sees (the triage read and GET /tickets/{id}/macro-suggestions)

MACRO_HISTORY_DAYS = 90
MACRO_MIN_USES = 3  # fewer runs say little about what people do for an intent


def merge_macros(
    ai_picks: Iterable[Mapping[Any, Any]], history: Iterable[Mapping[Any, Any]],
    names: Mapping[str, str], floor: float,
) -> list[dict[str, Any]]:  # fmt: skip
    """Up to SUGGESTIONS_MAX macros: those people used most for this intent (no AI needed)
    and the AI's picks at or above `floor`, each once; a macro that no longer exists is
    never shown. `source`: history, ai or both."""
    out: dict[str, dict[str, Any]] = {}
    for row in history:
        mid = str(row["id"])
        if mid in names:
            out[mid] = {"macro_id": mid, "name": names[mid], "source": "history",
                        "uses": int(row["uses"]), "confidence": None}  # fmt: skip
    for pick in ai_picks:
        mid = str(pick.get("value"))
        confidence = float(pick.get("confidence") or 0)
        if mid not in names or confidence < floor:
            continue
        if mid in out:
            out[mid].update(source="both", confidence=confidence)
        else:
            out[mid] = {"macro_id": mid, "name": names[mid], "source": "ai", "uses": None,
                        "confidence": confidence, "reason": pick.get("reason")}  # fmt: skip
    ranked = sorted(
        out.values(),
        key=lambda m: (m["source"] != "both", -(m["uses"] or 0), -(m["confidence"] or 0)),
    )
    return ranked[:SUGGESTIONS_MAX]
