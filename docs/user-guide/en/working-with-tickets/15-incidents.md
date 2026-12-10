---
title: Handle many tickets about one problem (incidents)
slug: incidents
topic: working-with-tickets
order: 15
summary: When many customers report the same problem, CeDesk groups their tickets into one incident, so you handle it once and update everyone together.
status: draft
updated: 2026-11-25
who: Supervisors and Admins
plan: All workspaces
routes:
  - GET /api/v1/incidents
  - POST /api/v1/incidents
  - GET /api/v1/incidents/{incident_id}
  - PATCH /api/v1/incidents/{incident_id}
  - POST /api/v1/incidents/{incident_id}/tickets
  - DELETE /api/v1/incidents/{incident_id}/tickets/{ticket_id}
  - POST /api/v1/incidents/{incident_id}/update
  - POST /api/v1/incidents/{incident_id}/resolve
  - GET /api/v1/tickets/{ticket_id}/incident
  - GET /api/v1/incident-settings
  - PUT /api/v1/incident-settings
related:
  - working-with-tickets/one-customer-one-issue
  - automation/topics-and-card-redaction
---

If 80 customers write in because payments fail after a release, that is one problem, not 80. An incident groups those tickets, so one person owns the problem and every customer gets the same update.

> **Who can do this:** Supervisors and Admins. Agents see on a ticket that it is part of an incident.

## Incidents CeDesk finds

Every couple of minutes CeDesk counts the new tickets of the last hour by topic and by tag. When 10 or more share one (not "General question"), it suggests an incident with those tickets, and Supervisors and Admins get a notification. Each ticket gets the line "Part of INC-12".

A suggestion sends nothing to customers. Open it and choose:

- **Take it on**: the incident becomes open. Give it an owner and a team.
- **Dismiss**: it isn't a real incident. Its tickets are free again.

While an incident is suggested or open, new tickets with its topic or tag join it by themselves.

## Open one yourself

Select **New incident**, give it a title, and add tickets. To have new tickets join it, choose a topic or a tag for it. A ticket can be in one open incident at a time.

## Update every customer

Select **Update customers** and write the update. CeDesk first shows how many customers it will reach. Confirm, and each ticket gets your text as a normal reply, by email or in the portal, as if you had replied on each one. Erased customers are skipped. At most 2,000 tickets.

## Resolve it

Select **Resolve**. Optionally write a last update, and choose whether to resolve the tickets too. Each ticket is resolved the normal way: customer surveys are sent and SLAs stop.

If your workspace requires a resolution receipt, CeDesk won't resolve tickets that need one. It tells you how many. Resolve those one by one, or resolve the incident alone.

## Change when CeDesk suggests one

Admins: **Settings › Service › Incidents**. Set how many tickets (3 to 1,000, default 10) over how many minutes (10 to 1,440, default 60).

## Check it worked

The incident lists its tickets and how many are still open. After an update, each ticket shows your reply.

## Troubleshooting

| What you see | Why | What to do |
|--------------|-----|------------|
| "… of the tickets are already in an incident. Remove them from it first." | A ticket is in another open incident. | Remove it there first. |
| "This incident is dismissed. Reopen it to change its tickets." | Dismissed and resolved incidents take no tickets. | Open it again first. |
| "… tickets need a resolution receipt." | Your workspace requires receipts. | Resolve those tickets one by one, or resolve the incident without its tickets. |
| "An update reaches at most 2000 tickets." | The incident is very large. | Split it into smaller incidents. |
| "Too many bulk changes. Try again in … seconds." | Updates count as bulk changes. | Wait and try again. |
