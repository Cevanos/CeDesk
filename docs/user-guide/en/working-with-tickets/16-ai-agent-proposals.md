---
title: Approve what an AI agent proposes
slug: ai-agent-proposals
topic: working-with-tickets
order: 16
summary: An AI agent connected to your workspace suggests replies, notes and changes. You approve, edit or reject each one.
status: draft
updated: 2026-11-25
who: Agents, Supervisors and Admins
plan: All workspaces
routes:
  - GET /api/v1/tickets/{ticket_id}/proposals
  - POST /api/v1/proposals/{proposal_id}/approve
  - POST /api/v1/proposals/{proposal_id}/reject
related:
  - developers/ai-agent-contract-v1
  - ticket-tools/approvals
---

Your workspace can connect any AI agent, not only Cevanos. The agent reads tickets and suggests what to do. Nothing reaches a customer until a person approves it.

> **Who can do this:** Approving a reply needs the right to reply, a note the right to add notes, and a field change the right to change fields. Admins make the agent's key (Settings › API keys, access **AI agent**).

## Decide a proposal

Open the ticket. **AI proposals** lists what the agent suggested, newest first:

- **Approve**: the reply is sent (or the note added, or the change made) as you, the normal way.
- **Edit and send** (replies only): change the words, then send. The proposal shows "edited and sent".
- **Reject**: optionally say why. The agent sees your reason.

Each proposal is decided once. A proposal nobody decides within 24 hours expires.

## Approval requests and handovers

An agent may ask for an approval, such as a refund. It shows under **APPROVALS** with no named approver: anyone who may approve decides it. When an agent hands a ticket over, it adds an internal note with its summary and the ticket goes back to its team's queue, unassigned.

## What the agent can't do

It can't send a reply, change a ticket, or see private notes, the customer's email or phone, settings, members or exports. An Admin can limit it to some teams. Everything it does is in the audit log.

## Troubleshooting

| What you see | Why | What to do |
|--------------|-----|------------|
| "This proposal was already approved." | Someone decided it first. | Nothing to do. |
| "Only a reply can be edited before it is sent." | You edited a note or a change. | Approve it as it is, or reject it. |
| No proposals appear | The agent isn't connected, or its key is limited to other teams. | Ask an Admin to check the key. |
