---
title: The AI agent contract (version 1)
slug: ai-agent-contract-v1
topic: developers
order: 10
summary: Connect any AI agent to CeDesk. It reads tickets and proposes replies; people approve what goes out.
status: draft
updated: 2026-11-25
who: Developers
plan: All workspaces
routes:
  - GET /api/v1/agent/tickets
  - GET /api/v1/agent/tickets/{ticket_id}
  - POST /api/v1/agent/tickets/{ticket_id}/proposals
  - GET /api/v1/agent/proposals
  - POST /api/v1/agent/tickets/{ticket_id}/action-requests
  - POST /api/v1/agent/tickets/{ticket_id}/handover
  - GET /api/v1/tickets/{ticket_id}/proposals
  - POST /api/v1/proposals/{proposal_id}/approve
  - POST /api/v1/proposals/{proposal_id}/reject
related:
  - developers/authentication
  - developers/webhooks-guide
---

Any AI agent can work in CeDesk: yours, a vendor's, or an open-source one. It reads the tickets it is allowed to read and proposes what to do. A person approves every reply before the customer sees it. You don't need a Cevanos connection, and no Cevanos credits are spent.

> **Who can do this:** An Admin makes the key. The agent uses it. Agents, Supervisors and Admins decide the proposals.

## 1. Make an AI agent key

An Admin makes an API key with access **AI agent** (`"access": "ai_agent"`), and optionally the teams whose tickets it may read (`team_ids`; none: every team). The key is shown once.

```
curl -X POST "$CEDESK_URL/api/v1/api-keys" -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "Support bot", "access": "ai_agent", "team_ids": ["<team id>"]}'
```

## 2. What the key may and may not do

| May | May not |
|-----|---------|
| Read the open and pending tickets of its teams | Read other teams' tickets (they answer 404) |
| Read a ticket's conversation and a short customer card | See private notes, the customer's email, phone or custom attributes |
| Propose a reply, a note or a field change | Send a reply, add a note or change a field itself |
| Ask a person to approve an action (a refund) | Approve anything |
| Hand a ticket over to people | Touch settings, members, API keys, exports, privacy or the audit log |

Any other route answers 403. Card numbers are taken out of every message the agent reads. Every call is in the audit log (area `ai_agent`) with the key's id.

## 3. The version header

Send `X-CeDesk-Agent-Contract: 1` with each request. Every answer carries it. If you send another number, CeDesk answers 422, so an agent built for a later contract never half-works. Version 1 only gains fields; anything that would break your agent comes as version 2.

## 4. Read

- `GET /api/v1/agent/tickets?status=open&status=pending`: newest first, paged with `cursor` (see Paging).
- `GET /api/v1/agent/tickets/{id}`: the ticket, its latest 50 messages (customer, agent and AI; oldest first) and `customer` (`name`, `vip`, `organization`, `customer_since`, `tickets`, `open_tickets`; null when the customer was erased).

## 5. Propose

`POST /api/v1/agent/tickets/{id}/proposals`:

| kind | body |
|------|------|
| `reply` | `{"text": "..."}` (at most 10,000 characters) |
| `note` | `{"text": "..."}` |
| `field_change` | any of `priority` (urgent, high, medium, low), `tags` (to add), `fields` (custom field values), `type_id` |

A person sees it on the ticket and approves (it is sent or applied as them; a reply may be edited first: `edited_and_sent`), or rejects it with a reason. A proposal nobody decides expires after 24 hours. Read your proposals and their decisions with `GET /api/v1/agent/proposals?ticket_id=…`.

## 6. Ask for an approval, or hand over

- `POST /api/v1/agent/tickets/{id}/action-requests` `{"what"?, "amount"?, "currency"?}`: anyone who may approve decides it. The ticket gets a line.
- `POST /api/v1/agent/tickets/{id}/handover` `{"summary", "reason"}`: an internal note with your summary, and the ticket goes back to its team's queue, unassigned.

## 7. Events

Add a webhook (see Webhooks) for:

- `ticket.created` and `message.created`: something new to read.
- `proposal.decided`: `proposal: {id, kind, state, key_id}` (`approved`, `edited_and_sent`, `rejected` or `expired`).
- `approval.decided`: a decision on an approval request.

Events carry ids, never message text: read the ticket to see it.

## 8. Limits

Each AI agent key may make 120 requests a minute, within the workspace's budget for all its keys (see Errors and limits). Over it: 429 with `Retry-After`.

## A sample agent

`scripts/sample_ai_agent.py` reads the newest open ticket and proposes a reply:

```
CEDESK_URL=https://desk.example.com CEDESK_AGENT_KEY=cdk_… python scripts/sample_ai_agent.py
```

## Troubleshooting

| What you see | Why | What to do |
|--------------|-----|------------|
| 403 "Only an AI agent key (access ai_agent) can use the agent routes." | Another key or a person's token. | Use the AI agent key. |
| 403 "An AI agent key can only use the agent routes." | The key called another part of the API. | Use the agent routes. |
| 404 on a ticket you can list in CeDesk | The ticket is in a team the key isn't given. | Ask an Admin to add the team to the key. |
| 422 "This CeDesk speaks agent contract 1." | The version header isn't 1. | Send `X-CeDesk-Agent-Contract: 1`. |
| 409 "This proposal was already approved." | A person already decided. | Nothing to do. |
