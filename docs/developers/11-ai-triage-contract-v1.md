---
title: AI Triage (contract version 1)
slug: ai-triage-contract-v1
topic: developers
order: 11
summary: How CeDesk asks Cevanos to triage a ticket, what comes back, and what CeDesk does with it.
status: published
updated: 2026-12-18
who: Developers, Admins
plan: Workspaces connected to Cevanos
routes:
  - GET /api/v1/ai/triage/settings
  - PUT /api/v1/ai/triage/settings
  - GET /api/v1/ai/triage/stats
  - GET /api/v1/triage/intents
  - POST /api/v1/triage/intents
  - PATCH /api/v1/triage/intents/{intent_id}
  - DELETE /api/v1/triage/intents/{intent_id}
  - GET /api/v1/tickets/{ticket_id}/triage
  - POST /api/v1/tickets/{ticket_id}/triage
  - POST /api/v1/tickets/{ticket_id}/triage/feedback
  - POST /api/v1/tickets/{ticket_id}/escalation/clear
  - POST /api/v1/tickets/{ticket_id}/spam
  - DELETE /api/v1/tickets/{ticket_id}/spam
  - POST /api/v1/messages/{message_id}/redact
  - GET /api/v1/ai/triage/accuracy
  - POST /api/v1/ai/triage/undo-bulk
related:
  - developers/ai-agent-contract-v1
---

AI Triage reads a new ticket (and each new customer reply) and says what it is about: the intent, category, urgency, sentiment, emotion, language, team, type and tags, plus a short summary, the things the customer mentioned, and whether a reply is needed. The answer comes from Cevanos. CeDesk decides what to do with it.

AI Triage is **off** by default. Without a Cevanos connection nothing is sent and CeDesk works as before (keyword topics included).

> **Who can do this:** Admins with Manage AI change the settings and intents. Anyone who may see a ticket sees its triage (Observe results: only people with Manage AI, unless the Admin shares them).

## 1. Modes

| Mode | What happens |
|---|---|
| Off | Nothing is sent. |
| Observe | Each ticket is triaged and the result stored. Nothing on the ticket changes. |
| Suggest | Intent, urgency, emotion, sentiment, category and language are stored on the ticket. Priority, team, type and tags are proposals a person applies (or the autonomy level asks first). |
| Automatic | Confident results are applied within each action's autonomy level and guardrails. Needs `CEDESK_AI_TRIAGE_AUTOMATIC=true` on the server (default false); otherwise the workspace runs as Suggest. |

Rules in every mode:

1. **People win.** A value a person set is never changed by AI. Tags a person removed are never added back.
2. **Rules beat AI.** A value a rule set on "When AI Triage finishes" wins over the AI proposal.
3. **Priority is never lowered by AI** and a ticket is **never closed** by AI, even when no reply is needed.
4. Imported tickets are never triaged.

## 2. The request CeDesk sends

`POST {cevanos}/v1/tickets/triage` with the workspace's Cevanos key, `X-Contract-Version: 1` and an `Idempotency-Key` (the same key on every retry of one run).

```json
{
  "contract_version": "1.0",
  "ticket": {
    "ref": "opaque id",
    "channel": "email",
    "subject": "Refund",
    "created_at": "2026-12-17T10:00:00+00:00",
    "trigger": "created",
    "status": "open",
    "current": {"priority": "medium", "team_id": null, "type_id": null, "tags": []},
    "messages": [{"id": "opaque", "author": "customer", "at": "…", "text": "…"}],
    "previous": {"intent": null, "sentiment": null}
  },
  "customer": {"vip": false, "tickets_90d": 2, "customer_since_days": 400},
  "offer": {
    "intents": [{"key": "refund_request", "label": "Refund", "description": "", "category": null}],
    "categories": [], "types": [], "teams": [], "tags": [],
    "languages": "iso639-1", "entity_kinds": ["order_id", "…"],
    "emotions": ["frustrated", "…"], "urgencies": ["urgent", "high", "medium", "low"]
  },
  "want": ["intent", "urgency", "…"],
  "examples": [],
  "options": {"max_tags": 5}
}
```

What is never sent: names, email addresses, phone numbers, internal notes, agent names, card numbers (removed before sending), attachments. `customer` is sent only when "Send customer history" is on, as numbers.

## 3. The answer

`data` holds only the fields in `want`, and each value is one of the offered ones:

```json
{"data": {
  "intent": {"value": "refund_request", "confidence": 0.91, "reason": "…", "evidence": ["my refund is still missing"]},
  "urgency": {"value": "high", "confidence": 0.8},
  "no_reply_needed": {"value": false, "confidence": 0.9, "kind": null}
}}
```

CeDesk checks the answer again: a value it did not offer is dropped (listed in the run's `dropped`), evidence must be the customer's own words, and a "no reply needed" is refused when the last customer message holds a question or an open problem ("Thanks, but my refund is still missing" needs a reply).

Errors: `402` no credits (the run is stored as `skipped_credits`; nothing else changes), `409`/`422` refused, `5xx`/timeouts retried after 1, 5 and 15 minutes (4 tries in all).

## 4. Settings

`GET/PUT /api/v1/ai/triage/settings`: `mode`, `capabilities`, `thresholds` (0.5–1 per field), `channels`, `send_history`, `store_summary`, `retention_days`, `debounce_seconds`, `max_runs_per_ticket_day`, `retriage_on_reply`, `rules_in_suggest`, `observe_visible_to_agents`. The answer also says `automatic_allowed`. Asking for `automatic` when it is not allowed is refused with `422`.

## 5. A ticket's triage

- `GET /api/v1/tickets/{id}/triage`: `state` (`none`, `pending`, `done`, `failed`, `held`), `mode`, `visible`, `latest` run, recent `runs`, the AI `proposals` (approve, reject and undo them with `/api/v1/ai/actions/{id}/approve|reject|undo`), `feedback` and `set_by`.
- `POST /api/v1/tickets/{id}/triage`: triage again now (Agents and up; one a minute; `409` while one waits).
- `POST /api/v1/tickets/{id}/triage/feedback`: `{"field": "intent", "verdict": "accept|reject|correct", "value": "…"}`. A correction is the person's value from then on.

The ticket list takes `ai_intent`, `ai_urgency`, `emotion`, `sentiment`, `topic`, `language`, `triage_state` and `type_id` filters, and each row carries `triage_state`, `ai_intent`, `ai_urgency`, `emotion`, `emotion_intensity` and `set_by`.

## 6. Rules

The rule event `ai_triaged` ("When AI Triage finishes") runs after a triage is stored, in Automatic (and in Suggest when `rules_in_suggest` is on). Its conditions: `ai_intent_in`, `ai_category_in`, `ai_urgency_in`, `ai_emotion_in`, `ai_confidence`, `ai_no_reply_needed`, plus the ticket conditions `priority_in`, `topic_in`, `language_in`, `type_in`, `team_in`, `tag_in`. AI conditions can't be used on "When a ticket is created" (the ticket is triaged after). A rule's change does not start AI Triage again.

## 7. Version 1.1 (Phase 2)

Version 1.1 only adds to version 1: a help desk on 1.0 and a Cevanos on 1.1 (or the other way round) keep working, because each side ignores keys it does not know.

**What CeDesk adds to the request** (only for the capabilities that are on):

| Key | What it is |
|---|---|
| `offer.fields` | Custom fields of the ticket's type that an Admin marked **AI may fill**, with `key`, `label`, `kind` and, for a select, its `options`. Only empty fields are offered. |
| `offer.skills` | The skills agents in the workspace have. |
| `offer.escalation_reasons` | `legal`, `churn`, `chargeback`, `safety`, `press`, `repeated_failure`, `abuse`. |
| `offer.spam_kinds` | `marketing`, `phishing`, `abuse`, `irrelevant`. |
| `offer.complexity` | `simple`, `standard`, `complex`. |
| `offer.sensitive_kinds` | `password`, `government_id`, `bank_account`, `health`, `other`. |
| `offer.intents[].required_info` | What that kind of request usually needs (keys such as `order_id`). |
| `examples` | Up to 10 recent corrections by people in this workspace (field, AI value, right value, a short redacted subject excerpt). Off with `learn_from_corrections`. |

**What may come back** (each one is checked again by CeDesk; a value that fails is dropped and listed in `dropped`):

| Key | Shape | CeDesk's check |
|---|---|---|
| `fields` | `{"order_id": {"value": "1042", "confidence": 0.95, "evidence": ["…"]}}` | Only offered, empty fields. A select value must be an option; a text or number value must be in the customer's words. |
| `escalation` | `{"value": true, "reasons": ["legal"], "confidence": 0.9, "evidence": ["…"]}` | Reasons from the list; an escalation without a reason is dropped. |
| `spam` | `{"value": true, "kind": "phishing", "confidence": 0.85, "reason": "…"}` | Kind from the list. Spam is only ever **suggested**. |
| `missing_info` | `[{"item": "invoice_number", "why": "…", "confidence": 0.8}]` | Keys only; at most 5. |
| `complexity` | `{"value": "complex", "confidence": 0.8}` | From the list. |
| `required_skills` | `[{"value": "billing", "confidence": 0.9}]` | Only skills someone has. |
| `sensitive` | `[{"kind": "password", "message_id": "…", "confidence": 0.9}]` | Kinds and message ids only: the words are never stored. Only customer messages of this request. |

**CeDesk's own checks** (no AI needed, also when Cevanos is down):

- Escalation floor: the workspace's escalation keywords (built-in words when empty), a ticket reopened 3 times or more, or a negative VIP customer at 80 % emotion or more. A customer asking "don't escalate" changes nothing.
- Missing information: the intent's `required_info` items that are not in the ticket's fields or found entities. Items an agent already asked for since the last customer message are left out.
- Sensitive data patterns: IBAN (with its check digits), US SSN, Aadhaar, UK National Insurance number, PAN, and "my password is …".
- SLA breach risk: every 5 minutes, for open tickets with an SLA clock, from the team's median time over the last 30 days, the queue ahead and the agents free. `low`, `medium` or `high` (no history yet: at least `medium`). Imported and confirmed spam tickets are not scored.

**What happens with it:**

- Escalation sets `escalated_at` and `escalation_reasons` on the ticket, adds a line to the timeline and, with `escalation_notify`, tells the team's Supervisors (or the Admins) once per reason a day. `POST /api/v1/tickets/{id}/escalation/clear` (reassign right, or Supervisor/Admin) clears it; AI does not raise a cleared reason again. AI never replies alone to an escalated ticket (autonomy limit `never_escalated`, on for replies by default).
- Spam sets `spam_state` to `suspected` and changes nothing else, never for a VIP, and never again once a person decided. `POST /api/v1/tickets/{id}/spam` marks it (resolved quietly: no CSAT, no email, no rules; hidden from lists unless `spam_state` is asked for). `DELETE` puts back the status, team and assignee it had (`spam_state` becomes `cleared`). Nothing is deleted.
- Fields: a proposal of kind `fields` (Suggest; Automatic only at the threshold with a quoted value). Filled fields are never overwritten.
- Intent changes need a clearly better confidence than the last run (5 points); the timeline says "Intent changed: a → b".
- Reopen: a customer reply on a resolved ticket triages it again (`trigger: reopen`), unless `retriage_on_reopen` is off.
- Translation: with `auto_translate` on and the language at 90 % or more, the customer's message is translated for the assignee (from their language skills, `language_skills` maps codes to skills) or the team's language.
- Drafts: AI reply drafts are told what is still missing (`ask_for`), so they ask the customer for it.
- Learning: a person changing a value AI set less than a day ago is stored as `edited_after` feedback.

**New routes:**

- `POST /api/v1/messages/{id}/redact` `{"kind": "password"}` replaces what CeDesk's patterns find with `[password removed]`; `{"kind": "other", "text": "…"}` replaces those exact words. Stored translations of the message are deleted. The audit log keeps the kind, never the words. `409` when nothing of that kind is found.
- `GET /api/v1/ai/triage/accuracy?days=30` (Reports or Manage AI): per field, how often people accepted, rejected, corrected or changed an AI value soon after.
- `POST /api/v1/ai/triage/undo-bulk` `{"since", "until", "kinds"?, "team_id"?, "confirm"?}` (Manage AI or bulk edit; at most 7 days): without `confirm`, a preview of what AI Triage applied; with `confirm: true`, each item goes through the action log's own Undo. A change a person made since is skipped with the reason.

**New settings:** `retriage_on_reopen` (on), `escalation_notify` (on), `escalation_keywords` (`{"legal": ["lawyer"]}`), `language_skills` (`{"de": "german"}`), `auto_translate` (off), `learn_from_corrections` (on). New thresholds: `fields` 0.9, `escalation` 0.85, `spam` 0.8, `missing_info` 0.7, `complexity` and `required_skills` 0.75, `sensitive` 0.7.

**List filters and row fields:** `escalated`, `spam_state`, `sla_risk`, `complexity`; rows carry `escalated_at`, `escalation_reasons`, `spam_state`, `spam_kind`, `complexity`, `sla_risk`, `sla_risk_factors`.

**Rules:** new conditions `ai_escalation` (`reasons`), `ai_spam`, `ai_missing_info`, `ai_sensitive_data`, `ai_complexity_in` (`values`), `ai_triage_changed` (`fields`), `ai_reopened` (all only after AI Triage), and `sla_risk_in` (`risks`, any event). New action `notify_supervisors` (`note`, at most 200 characters; once a day per ticket).


## 8. Version 1.2 (Phase 3)

Version 1.2 only adds to 1.1, in the same way: each side ignores keys it does not know, and a block that fails CeDesk's checks is dropped alone (listed in `dropped`). Every block below is asked for only when its capability is on (`next_action`, `macro_suggestions`, `article_suggestions`, `ai_resolvable`; all on by default once AI Triage is on).

**What CeDesk adds to the request:**

| Key | What it is |
|---|---|
| `offer.macros` | Up to 30 macros: `id`, `name` and `description`. The description says what the macro does ("sends a reply · adds tag refund · sets status resolved"), **never the words of its reply or note**. |
| `offer.next_action_kinds` | `ask_info`, `apply_macro`, `reply`, `escalate`, `wait`, `resolve`. |
| `offer.articles` | Up to 5 **published** help center articles found from the subject and the newest customer message: `id`, `title`, a short `excerpt`. Never a draft. |
| `offer.resolvable_blockers` | `needs_account_change`, `needs_refund`, `needs_investigation`, `needs_human_judgement`, `missing_info`, `policy_exception`, `upset_customer`, `other`. |

**What may come back:**

| Key | Shape | CeDesk's check |
|---|---|---|
| `next_action` | `{"kind": "apply_macro", "macro_id": "…", "steps": ["…"], "reason": "…", "confidence": 0.8}` | Kind from the list; `macro_id` only for `apply_macro` and only an offered id (otherwise the whole block is dropped). At most 3 steps of 160 characters; card numbers removed. |
| `macro_suggestions` | `[{"value": "<macro id>", "confidence": 0.8, "reason": "…"}]` | Offered ids only, each once, best first, at most 3. |
| `article_suggestions` | `[{"value": "<article id>", "confidence": 0.8}]` | Offered ids only, at most 3; the article must still be published when it is shown. |
| `ai_resolvable` | `{"value": true, "blockers": [], "confidence": 0.95}` | Blockers from the list (an unknown one counts as `other`). CeDesk stores `eligible`: true only when the value is true, there is no blocker and the confidence is at least 0.9 (a lower workspace threshold cannot lower that floor). |

**What happens with it** (nothing here changes a ticket):

- The triage read (`GET /api/v1/tickets/{id}/triage`) has an `assist` block: `next_action` (with `macro_name`; hidden when its macro was deleted), `macros` (people's history first, see below), `articles` (`article_id`, `title`, `slug`, `confidence`), `ai_resolvable`.
- Rules: new condition `ai_resolvable` (`value`, default true; only "When AI Triage finishes").
- Autonomy: new limit `only_ai_resolvable` (off by default). With it on, an AI reply is never sent alone unless the latest triage found the ticket eligible; it can only make a level stricter.

**CeDesk's own features (no AI call, no data to Cevanos):**

- `GET /api/v1/tickets/{id}/macro-suggestions`: up to 3 macros, from what people in this workspace ran on tickets of the same AI intent in the last 90 days (at least 3 uses) and the AI's picks: `macro_id`, `name`, `source` (`history`, `ai`, `both`), `uses`, `confidence`. Running one is the usual `POST /api/v1/tickets/{id}/macros/{macro_id}`. Each run by a person is logged (`hd_macro_use`); a run by AI is not.
- `GET /api/v1/tickets/{id}/agent-suggestions` (the right to assign others; setting `agent_suggestions`, off by default): up to 3 agents of the ticket's team with a score and plain reasons (same-intent tickets resolved in 90 days, skills, CSAT, open tickets, away now). Never someone deactivated, a light agent, outside the team or on leave. **Nothing about agents is sent to Cevanos.** Suggest only: assigning is still a person's click.
- `GET /api/v1/rules/suggestions` (the rules right): mined once a week from the last 90 days. When people set the same team, priority or type by hand on more than 70 % of at least 20 triaged tickets of one intent, a rule is suggested (`rule` is ready for `POST /api/v1/rules/replay`). `POST …/{id}/accept` (`{"enabled": false}` by default) creates it, audited; `POST …/{id}/dismiss` never offers it again. Tags are not mined (CeDesk does not know who added a tag).
- Reports: new group-by `ai_intent` (the ticket's AI intent, or for a backfilled ticket the intent of its latest stored run).

**Similar tickets (C26).** With the setting `similar_index` on (off by default), CeDesk keeps Cevanos's per-workspace index of resolved tickets up to date: every 5 minutes it sends new resolved tickets' **AI summaries** (redacted, at most 300 characters) and intent, never a message, name or email, and removes merged tickets and tickets of erased customers. Once a day it pages through what the index holds and deletes what CeDesk no longer has. Turning the setting off removes everything.

| Route (Cevanos) | Body | Answer |
|---|---|---|
| `POST /v1/tickets/similar/index` | `{"index": [{"ref", "summary", "intent", "resolved_at"}], "delete": ["ref"]}` (at most 100 and 500) | `{"indexed", "deleted"}` |
| `POST /v1/tickets/similar` | `{"ref", "text": "<the ticket's AI summary>", "intent", "limit": 10}` | `{"similar": [{"ref", "score"}]}` |
| `POST /v1/tickets/similar/refs` | `{"after": null, "limit": 1000}` | `{"refs": [...], "next": "<ref>" or null}` |

`GET /api/v1/tickets/{id}/similar` shows up to 5: `source` is `index` (refs CeDesk still has and the reader may see, score at least 0.7), `fallback` (no index, or Cevanos down: resolved tickets of the same AI intent sharing an order id or another entity, last 30 days) or `none`.

**Backfill (C33).** An Admin (Manage AI) can triage tickets created before AI Triage was on:

1. `POST /api/v1/ai/triage/backfill/estimate` `{"start", "end", "include_imported": false}` (ISO times with a zone, at most 365 days, not in the future): `{"tickets", "credits", "per_ticket", "basis_runs", "hours", "is_estimate": true, "too_many"}`. Nothing is queued. `credits` is null until there are live runs to average.
2. `POST /api/v1/ai/triage/backfill` with the same body and `"confirm": true`: one backfill at a time per workspace, at most 50,000 tickets. Audited.
3. The worker queues at most 360 tickets an hour (a fifth of AI Triage's capacity) and only when no live triage waits. It pauses while AI Triage is off or Cevanos is not ready.
4. `GET /api/v1/ai/triage/backfill` lists the last 20 with progress; `DELETE /api/v1/ai/triage/backfill/{id}` stops one (what is queued is cancelled); `POST …/{id}/resume` goes on.

A backfill run is **always observe-only**, whatever the workspace's mode: the run is stored (`status: stored_only`, `backfill_id`), nothing is applied to the ticket and no rule runs. Tickets already triaged, merged tickets and tickets of erased customers are left out; imported tickets only when `include_imported` is true. The request's `ticket.trigger` is `backfill`.
