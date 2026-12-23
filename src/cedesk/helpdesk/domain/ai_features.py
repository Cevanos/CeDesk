"""The AI features and whether someone may use them (AI-native plan, section 1). Pure.

CeDesk has no AI of its own: every AI feature asks Cevanos with the workspace's key. So a
feature is usable only when the workspace has a working Cevanos connection; otherwise it is
**locked**: still listed (the screens show it with "Available with Cevanos"), and its
routes refuse. This is the same in every edition and on every server, our cloud or a
self-hosted copy: one codebase, the lock depends only on the connection.

- `Feature`: one key per AI feature, the existing buttons (AI1-AI7) and the planned ones.
- `BUILT`: the features that exist. A planned feature is `not_built` until its PR adds it
  here, whatever the connection, so no screen offers what isn't there.
- `AiState`: the workspace's AI state, first that applies: `not_connected` (no
  connection), `key_unreadable` (the saved key can't be opened: the server's secret key
  changed), `off` (the emergency switch), `credits_exhausted` (Cevanos answered 402),
  `down` (Cevanos failed 3 times in 5 minutes), `daily_cap` (today's AI calls are used
  up), else `ok`.
- `view`: what one person sees for one feature, from the workspace's state and their role:
  `not_built`, then the workspace's lock, then `no_access` (their role, or an API key, can't
  use it), else `available`. The server checks the same things again on every call.
- Safety controls (switching AI off, undo, rejecting a proposal, history, usage) are never
  features: they must work in every state, so they are not in `Feature` and never locked.
"""

from dataclasses import dataclass
from enum import StrEnum

from cedesk.helpdesk.domain.auth import Caller
from cedesk.helpdesk.domain.permissions import Action


class Feature(StrEnum):
    # The AI buttons that exist today (md section 16)
    summary = "summary"  # AI1: summary of a ticket
    improve = "improve"  # AI2: improve writing
    translation = "translate"  # AI3: translate a message or a reply (not `translate`: str has one)
    draft = "draft"  # AI4: suggested reply, on request
    orders = "orders"  # AI5: orders and payments from Cevanos's stores
    contact = "contact"  # AI6: the real customer behind a Cevanos chat (automatic)
    ai_report = "ai_report"  # AI7: the AI card in Reports
    # The AI-native features (CEDESK_AI_TOP10_BUILD_PLAN.md), not built yet
    drafts_ahead = "drafts_ahead"  # 2: reply drafted in advance
    autonomy = "autonomy"  # 4: letting the AI act (raising a level above Off)
    handover_insights = "handover_insights"  # W1: every handover teaches Cevanos
    briefing = "briefing"  # 1: today briefing
    simulation = "simulation"  # W2: test autonomy on last week's tickets
    ask = "ask"  # 6: "ask or tell" box
    import_mapping = "import_mapping"  # 8: AI import mapping
    nl_rules = "nl_rules"  # 5: rules in plain words
    learning = "learning"  # 12: learning from edits
    weekly_summary = "weekly_summary"  # 7: weekly report summary
    help_gaps = "help_gaps"  # 9: help-center gaps
    cross_language = "cross_language"  # 13: duplicates and merge across languages
    triage = "triage"  # AI Triage (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md, Phase 1)


BUILT = frozenset(
    {
        Feature.summary,
        Feature.improve,
        Feature.translation,
        Feature.draft,
        Feature.orders,
        Feature.contact,
        Feature.ai_report,
        Feature.autonomy,
        Feature.drafts_ahead,
        Feature.briefing,
        Feature.nl_rules,
        Feature.simulation,
        Feature.ask,
        Feature.import_mapping,
        Feature.weekly_summary,
        Feature.cross_language,
        Feature.help_gaps,
        Feature.learning,
        Feature.handover_insights,
        Feature.triage,
    }
)
"""Features that exist. Each AI-native PR adds its feature here."""

NEEDS: dict[Feature, Action] = {
    Feature.summary: Action.read_ticket,
    Feature.improve: Action.read_ticket,
    Feature.translation: Action.read_ticket,
    Feature.draft: Action.reply,
    Feature.orders: Action.read_ticket,
    Feature.ai_report: Action.reports,
    Feature.autonomy: Action.read_ticket,
    Feature.drafts_ahead: Action.reply,
    Feature.briefing: Action.read_ticket,
    Feature.nl_rules: Action.settings,
    Feature.simulation: Action.manage_ai,
    Feature.ask: Action.read_ticket,
    Feature.import_mapping: Action.settings,
    Feature.weekly_summary: Action.reports,
    Feature.cross_language: Action.reply,
    Feature.help_gaps: Action.settings,
    Feature.learning: Action.manage_ai,
    Feature.handover_insights: Action.manage_ai,
    # Seeing a ticket's triage needs only the ticket; re-triage and feedback check
    # `change_fields` themselves, settings and intents `manage_ai`.
    Feature.triage: Action.read_ticket,
}
"""The right a person needs, as the route checks it. Features not here (AI6 runs by itself
during a handover) need none."""

READS = frozenset({Feature.orders, Feature.contact, Feature.ai_report, Feature.simulation})
"""Reads of Cevanos's stores and numbers, and the autonomy test (W2: no Cevanos call at
all): they spend no AI credits, so neither the daily cap nor running out of credits stops
them. Every other feature is counted."""

FOR_API_KEYS = frozenset({Feature.ai_report, Feature.orders, Feature.contact})
"""Features an API key may use: Cevanos's numbers and reads of its stores, as before the
gate. The rest are for people signed in: they spend the Cevanos workspace's AI credits on
someone's behalf."""


class AiState(StrEnum):
    not_connected = "not_connected"
    key_unreadable = "key_unreadable"
    off = "off"  # the emergency switch is on
    credits_exhausted = "credits_exhausted"  # Cevanos answered 402
    down = "down"  # Cevanos can't be reached just now
    daily_cap = "daily_cap"  # today's AI calls are used up
    ok = "ok"


class FeatureState(StrEnum):
    available = "available"
    locked = "locked"  # no working connection: "Available with Cevanos"
    off = "off"  # the emergency switch is on
    paused = "paused"  # Cevanos down, out of credits, or today's cap reached
    no_access = "no_access"  # this person's role (or an API key) can't use it
    not_built = "not_built"  # planned, not in this version yet


LOCKED = "Available with Cevanos. Connect Cevanos in Settings to use this."
KEY_UNREADABLE = (
    "The saved Cevanos key can't be read on this server. An Admin enters it again in "
    "Settings, Cevanos."
)
OFF = "AI is switched off for this workspace."
DOWN = "AI is paused: Cevanos can't be reached. Try again later."
CREDITS = "AI is paused: the Cevanos credits are used up."
DAILY_CAP = "AI is paused: today's AI limit is reached. It starts again at midnight (UTC)."
NO_ACCESS = "Your role can't use this."
NOT_FOR_KEYS = "AI help is for people signed in, not API keys."
NOT_BUILT = "Coming in a later CeDesk version."

_STATES: dict[AiState, tuple[FeatureState, str | None]] = {
    AiState.ok: (FeatureState.available, None),
    AiState.not_connected: (FeatureState.locked, LOCKED),
    AiState.key_unreadable: (FeatureState.locked, KEY_UNREADABLE),
    AiState.off: (FeatureState.off, OFF),
    AiState.down: (FeatureState.paused, DOWN),
    AiState.credits_exhausted: (FeatureState.paused, CREDITS),
    AiState.daily_cap: (FeatureState.paused, DAILY_CAP),
}


# AI Triage on the business's own AI key (own-key plan): the same states, own words.
OWN_KEY_UNREADABLE = (
    "The saved AI key can't be read on this server. An Admin enters it again in Settings, "
    "AI, Triage."
)
OWN_KEY_DAILY_LIMIT = (
    "AI Triage is paused: today's limit for your AI key is reached. It starts again at "
    "midnight (UTC)."
)
_OWN_KEY_REASONS = {AiState.key_unreadable: OWN_KEY_UNREADABLE,
                    AiState.daily_cap: OWN_KEY_DAILY_LIMIT}  # fmt: skip


@dataclass(frozen=True)
class View:
    state: FeatureState
    reason: str | None  # the sentence to show next to a feature that isn't available


def view(feature: Feature, state: AiState, caller: Caller) -> View:
    """What this person sees for this feature (see module doc for the order)."""
    if feature not in BUILT:
        return View(FeatureState.not_built, NOT_BUILT)
    found, reason = _STATES[state]
    if feature in READS and state in (AiState.daily_cap, AiState.credits_exhausted):
        found, reason = FeatureState.available, None
    if found is not FeatureState.available:
        return View(found, reason)
    if caller.api_key_id is not None and feature not in FOR_API_KEYS:
        return View(FeatureState.no_access, NOT_FOR_KEYS)
    needs = NEEDS.get(feature)
    if needs is not None and not caller.can(needs):
        return View(FeatureState.no_access, NO_ACCESS)
    return View(FeatureState.available, None)


def views(state: AiState, caller: Caller) -> dict[Feature, View]:
    return {feature: view(feature, state, caller) for feature in Feature}


def own_key_view(state: AiState, caller: Caller) -> View:
    """AI Triage when it runs on the business's own key (no Cevanos)."""
    shown = view(Feature.triage, state, caller)
    reason = _OWN_KEY_REASONS.get(state)
    return View(shown.state, reason) if reason is not None else shown
