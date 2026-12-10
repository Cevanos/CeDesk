---
title: See one customer's issue across tickets
slug: one-customer-one-issue
topic: working-with-tickets
order: 14
summary: Spot when a customer wrote about the same thing more than once, group the tickets, and work them as one issue.
status: draft
updated: 2026-11-25
who: Agents, Supervisors and Admins
plan: All workspaces
routes:
  - GET /api/v1/tickets/{ticket_id}/possible-duplicates
  - POST /api/v1/tickets/{ticket_id}/possible-duplicates/{other_id}/dismiss
  - GET /api/v1/tickets/{ticket_id}/issue
  - PUT /api/v1/tickets/{ticket_id}/issue/owner
related:
  - working-with-tickets/link-merge-and-child-tickets
  - automation/topics-and-card-redaction
---

A customer may email on Monday and call on Tuesday about the same order. CeDesk points out tickets that look like the same issue, so one person handles it once.

> **Who can do this:** Anyone who can read a ticket sees the suggestions and the issue. Dismissing a suggestion needs the right to change tickets. Giving the issue to someone else needs the right to assign others' tickets.

## Possible duplicates

Open a ticket. **Possible duplicates** lists up to 5 of the same customer's other open tickets from the last 7 days that look like the same issue, each with the reason, such as "same order #8392" or "also wrote by phone".

CeDesk scores each ticket: the same order number counts most, then the same topic and a similar subject, then the customer writing on another channel. The same topic alone is never enough. You only see tickets you are allowed to see.

For each suggestion:

- **Link** it when it is the same issue but both conversations should stay.
- **Merge** it when it is the same conversation. A merge can be undone for 30 days.
- **Not a duplicate** when it isn't. The two are never suggested together again.

Nothing is linked or merged unless you do it.

## The issue view

Select **Issue** on a ticket that has linked, child or merged tickets. You see:

- **Owner**: the person assigned to the oldest open ticket.
- **Status**: open while any ticket is open.
- **Timeline**: every ticket's messages in one list, newest first, each marked with its ticket and channel.

To give the whole issue to one person, select **Change owner**. Every open ticket of the issue is assigned to them. If you may not change one of the tickets, none of them changes.

## Change how far back to look

Admins: **Settings › Service › Topics & redaction**, **Look back for duplicates**: 1 to 30 days. The default is 7.

## Check it worked

After linking, both tickets show in the issue view. After **Not a duplicate**, the suggestion is gone from both tickets.

## Troubleshooting

| What you see | Why | What to do |
|--------------|-----|------------|
| No suggestions for an obvious duplicate | It is older than the look-back days, resolved, already linked, or in a team you can't see. | Link it by hand, or ask an Admin to look back further. |
| "Every ticket of this issue is resolved. Reopen one to give it an owner." | There is nothing open to assign. | Reopen the ticket that needs work. |
| "Look back between 1 and 30 days for possible duplicates." | The setting is out of range. | Choose 1 to 30. |
