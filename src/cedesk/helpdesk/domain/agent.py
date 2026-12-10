"""The universal AI agent interface (differentiator plan #8), contract version 1. Pure
rules.

- Any AI agent (not only Cevanos) works through an API key with access `ai_agent`. Such a
  key reaches `/api/v1/agent/...` only (and `/api/v1/me`): it reads the tickets of its
  teams (none listed: every team), proposes replies, notes and field changes, asks for an
  approval (a refund...), and hands a ticket over to people. It never sends a reply,
  changes a field, or touches settings, members, exports or privacy itself.
- A person decides each proposal: approve (sent or applied the normal way, as them; they
  may edit a reply first), or reject. A proposal nobody decided expires after 24 hours.
- Requests may send `X-CeDesk-Agent-Contract: 1`; another version is refused, so an agent
  built for a later contract never half-works. Answers always carry the header.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any

CONTRACT = "1"
CONTRACT_HEADER = "X-CeDesk-Agent-Contract"
EXPIRES_AFTER = timedelta(hours=24)
PER_MINUTE = 120  # requests per ai_agent key per minute, on top of the workspace's budget
TEXT_MAX = 10_000
SUMMARY_MAX = 2_000
REASON_MAX = 300
TEAMS_MAX = 50
MESSAGES_SHOWN = 50
FIELD_CHANGES = ("priority", "tags", "fields", "type_id")
PRIORITIES = ("urgent", "high", "medium", "low")
TAGS_MAX = 20


class ProposalKind(StrEnum):
    reply = "reply"
    note = "note"
    field_change = "field_change"


class State(StrEnum):
    proposed = "proposed"
    approved = "approved"
    edited_and_sent = "edited_and_sent"
    rejected = "rejected"
    expired = "expired"


class AgentError(ValueError):
    """A sentence for the agent or the person."""


def check_contract(sent: str | None) -> None:
    if sent is not None and sent.strip() != CONTRACT:
        raise AgentError(
            f"This CeDesk speaks agent contract {CONTRACT}. Send {CONTRACT_HEADER}: {CONTRACT}."
        )


def clean_text(value: Any, what: str, limit: int = TEXT_MAX) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise AgentError(f"Write the {what}.")
    if len(text) > limit:
        raise AgentError(f"The {what} can be at most {limit} characters.")
    return text


@dataclass(frozen=True)
class Proposal:
    kind: ProposalKind
    body: dict[str, Any]


def proposal(kind: ProposalKind, body: Mapping[str, Any]) -> Proposal:
    """A reply or note: `{"text"}`. A field change: any of priority, tags (to add), fields
    (custom field values), type_id."""
    if kind in (ProposalKind.reply, ProposalKind.note):
        return Proposal(kind, {"text": clean_text(body.get("text"), kind.value)})
    unknown = sorted(set(body) - set(FIELD_CHANGES))
    if unknown:
        raise AgentError(
            f"A field change may set {', '.join(FIELD_CHANGES)}; not {', '.join(unknown)}."
        )
    if not body:
        raise AgentError("Say which fields to change.")
    out: dict[str, Any] = {}
    if "priority" in body:
        if body["priority"] not in PRIORITIES:
            raise AgentError(f"priority is one of {', '.join(PRIORITIES)}.")
        out["priority"] = body["priority"]
    if "tags" in body:
        tags = body["tags"]
        if not isinstance(tags, list) or not all(isinstance(t, str) and t.strip() for t in tags):
            raise AgentError("tags is a list of words.")
        if len(tags) > TAGS_MAX:
            raise AgentError(f"At most {TAGS_MAX} tags.")
        out["tags"] = [t.strip() for t in tags]
    if "fields" in body:
        if not isinstance(body["fields"], dict) or not body["fields"]:
            raise AgentError("fields is an object of field names and values.")
        out["fields"] = dict(body["fields"])
    if "type_id" in body:
        if not isinstance(body["type_id"], str):
            raise AgentError("type_id is a ticket type's id.")
        out["type_id"] = body["type_id"]
    return Proposal(kind, out)


def changes(body: Mapping[str, Any]) -> dict[str, Any]:
    """A field change proposal as `tickets.change_ticket` takes it."""
    out: dict[str, Any] = {}
    if "priority" in body:
        out["priority"] = body["priority"]
    if "tags" in body:
        out["add_tags"] = list(body["tags"])
    if "fields" in body:
        out["fields"] = dict(body["fields"])
    if "type_id" in body:
        out["type_id"] = body["type_id"]
    return out


def decided_state(kind: str, edited: bool) -> State:
    if edited and kind != ProposalKind.reply.value:
        raise AgentError("Only a reply can be edited before it is sent.")
    return State.edited_and_sent if edited else State.approved


def in_scope(teams: tuple[Any, ...], team_id: Any) -> bool:
    """A key's team list; empty: every team."""
    return not teams or team_id in teams
