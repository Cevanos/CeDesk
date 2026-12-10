# Request: the smart agent workspace (screens for the front end)

For the front-end developer (differentiator #2). Most of this is front-end work; the API
adds two things. Fields: `docs/api/openapi.json`; the entry "2026-11-25: The agent
workspace" in `docs/api/CHANGELOG.md`. Regenerate `src/lib/api/schema.d.ts`.

## 1. "Waiting on us" (ticket list)

- `GET /api/v1/tickets?waiting=true`: only unresolved tickets whose customer wrote last.
  `waiting=false` leaves them out. Works with every other filter; a saved view may hold
  `"waiting": true`.
- Every row (and the ticket) has `waiting_since`. Show "waiting 2 h" on the row; make it the
  first quick filter ("Waiting on us"), and offer the view "Waiting on us, mine".

## 2. The side panel: one call

- `GET /api/v1/tickets/{id}/context` → `customer` (null when erased), `other_open_tickets`
  (5 at most), `waiting_since`, counts (`open_tasks`, `overdue_tasks`, `waiting_approvals`,
  `ai_proposals`, `open_children`), `incident`, `possible_duplicates`, and `needs`: the
  sentences of what still holds the ticket, most pressing first. Show `needs` at the top of
  the panel as a checklist; each links to its card (tasks, approvals, proposals, related,
  incident, possible duplicates).
- Load it with the ticket and again after any action on the ticket.

## 3. Front end only (no API change)

- One screen: the queue on the left, the conversation in the middle, the panel on the right.
- Keyboard first: `j`/`k` next/previous ticket, `r` reply, `n` note, `a` assign to me, `e`
  resolve, `/` search, `?` the list of shortcuts. Never steal keys while typing.
- Drafts kept per ticket in the browser until sent.
- Notifications: let each person mute kinds in the bell (front-end setting for now).
