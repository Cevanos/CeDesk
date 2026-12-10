---
title: See who is waiting on you, and everything about a ticket in one place
slug: customers-waiting-and-the-side-panel
topic: working-with-tickets
order: 17
summary: Find the customers waiting for an answer, and see the customer, their other tickets and what still holds a ticket without leaving it.
status: draft
updated: 2026-11-25
who: Agents, Supervisors and Admins
plan: All workspaces
routes:
  - GET /api/v1/tickets
  - GET /api/v1/tickets/{ticket_id}/context
related:
  - working-with-tickets/save-a-view
  - working-with-tickets/one-customer-one-issue
---

Two things save the most clicks: knowing who is waiting for you, and having what you need beside the conversation.

> **Who can do this:** Anyone who can read the ticket.

## Customers waiting on you

A ticket is **waiting** when the customer wrote last: their message came after the last reply from an agent or the AI. Private notes don't count as an answer. The wait ends when someone replies, and starts again when the customer writes again. Resolved tickets never wait.

In the ticket list, turn on **Waiting on us**. Each ticket shows how long the customer has waited. Save it as a view (for example "Waiting on us, mine") to keep it one click away.

## The side panel

Open a ticket. The side panel answers:

- **Who is the customer?** Name, email, VIP, company, customer since, how many tickets, and their average rating.
- **What else is open for them?** Up to 5 of their other unresolved tickets.
- **What still holds this ticket?** In order: the customer waiting, overdue tasks, approvals waiting, AI proposals waiting, open child tickets, open tasks, the incident it belongs to, and other tickets that look like the same issue.

## Troubleshooting

| What you see | Why | What to do |
|--------------|-----|------------|
| A ticket you answered still shows as waiting | Your message was a private note. | Reply to the customer. |
| The customer's other tickets look incomplete | Your role sees only your team's tickets. | Ask a Supervisor. |
