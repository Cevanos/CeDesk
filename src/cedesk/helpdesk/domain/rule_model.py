"""What a source rule becomes in CeDesk (import plan Phase 7), shared by every converter
(Zendesk, Freshdesk). No database, no HTTP.

Every source rule ends in exactly one bucket:
- `Draft`: every condition and action maps. Saved DISABLED in the Sandbox only. With notes
  it needs review (`compatibility` "review"); without, it is "full".
- `Refused`: at least one part has no CeDesk equivalent; every reason is listed and
  nothing is saved (never half a rule).
- `ReportOnly`: described in plain words for an Admin to rebuild by hand.

`original` keeps the source rule's own conditions and actions (with any credential
replaced by "[removed]") so the report shows what the source rule did.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

Compatibility = Literal["full", "review", "unsupported"]
REMOVED = "[removed]"


@dataclass(frozen=True)
class Draft:
    source_id: str
    title: str
    active: bool  # the source rule's own flag (the draft is saved disabled regardless)
    event: str
    conditions: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    notes: list[str] = field(default_factory=list)
    timer: dict[str, Any] | None = None  # time_passed drafts only


@dataclass(frozen=True)
class Refused:
    source_id: str
    title: str
    active: bool
    reasons: list[str]


@dataclass(frozen=True)
class ReportOnly:
    kind: Literal["automation", "sla_policy"]
    source_id: str
    title: str
    active: bool
    lines: list[str]  # what it does, in plain words
    hint: str  # where to rebuild it in CeDesk


Converted = Draft | Refused | ReportOnly


def compatibility(item: Converted) -> Compatibility:
    if isinstance(item, Draft):
        return "review" if item.notes else "full"
    return "unsupported"


# Credentials: never copied into a draft or shown back.

_SECRET_KEYS = re.compile(
    r"pass(word|wd)?|secret|token|api[_-]?key|auth|credential|bearer|signature|private",
    re.IGNORECASE,
)
_URL_USER = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s@]+@", re.IGNORECASE)
_URL_SECRET = re.compile(
    r"[?&](?:[a-z_]*(?:token|key|secret|password|signature|auth)[a-z_]*)=", re.IGNORECASE
)
_BEARER = re.compile(r"\b(?:bearer|basic)\s+[a-z0-9._~+/=-]{8,}", re.IGNORECASE)


def _secret_text(value: str) -> bool:
    return bool(_URL_USER.search(value) or _URL_SECRET.search(value) or _BEARER.search(value))


def has_credential(value: Any) -> bool:
    """Whether a source condition or action holds a credential: a key named like one with
    a value, a URL with a user:password or a token parameter, or an auth header value."""
    if isinstance(value, Mapping):
        for key, inner in value.items():
            if _SECRET_KEYS.search(str(key)) and inner not in (None, "", [], {}, False):
                return True
            if has_credential(inner):
                return True
        return False
    if isinstance(value, list | tuple):
        return any(has_credential(v) for v in value)
    return isinstance(value, str) and _secret_text(value)


# Actions that call an outside address: their whole target and payload are removed, not
# pattern-matched (a Slack/Zapier URL carries its secret in the path; a webhook body may be
# JSON text with tokens). Final review: these leaked through `original` and report lines.
_OUTBOUND_ACTIONS = frozenset({"notification_webhook", "notification_target", "trigger_webhook"})
_OUTBOUND_KEYS = frozenset({"url", "request_url", "endpoint", "headers", "custom_headers",
                            "auth_header", "content", "payload"})  # fmt: skip
_KEEP = frozenset({"field", "name", "operator"})


def redacted(value: Any) -> Any:
    """`value` with every credential replaced by "[removed]" (for `original`)."""
    if isinstance(value, Mapping):
        if str(value.get("field") or value.get("name") or "") in _OUTBOUND_ACTIONS:
            return {str(k): v if k in _KEEP else REMOVED for k, v in value.items()}
        return {
            str(k): REMOVED
            if (_SECRET_KEYS.search(str(k)) or str(k).lower() in _OUTBOUND_KEYS)
            and v not in (None, "", [], {}, False)
            else redacted(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redacted(v) for v in value]
    if isinstance(value, str) and _secret_text(value):
        return REMOVED
    return value
