# Request: incidents (screens for the front end)

For the front-end developer. The API is done and tested (differentiator #6); this is the
screens. Fields: `docs/api/openapi.json`; the entry "2026-11-25: Incidents" in
`docs/api/CHANGELOG.md`. Regenerate `src/lib/api/schema.d.ts`. All routes are under
`/api/v1`. Admins and Supervisors only (others get 403): show the menu entry only to them.
Errors carry a sentence in `error.message`: show it as it is.

## 1. Incidents list (new page, main menu "Incidents")

- `GET /incidents?state=suggested|open|resolved|dismissed&cursor=&limit=` →
  `{incidents[], next_cursor}`. Tabs: Suggested (badge with the count), Open, Resolved,
  Dismissed.
- Row: `label` (INC-12), `title`, state, `ticket_count` / `open_ticket_count`, owner, team,
  `created_by_name` (null → "Found by CeDesk"), `created_at`.
- **New incident**: `POST /incidents` with `title`, optional `ticket_ids`, `owner_id`,
  `team_id`, and `kind` (`topic` or `tag`) + `value` together.

## 2. Incident page

- `GET /incidents/{id}` → the incident plus `tickets[]` (at most 200, oldest first; each with
  `label`, `subject`, `status`, `channel`, `assignee_name`, `customer_erased`).
- Suggested: buttons **Take it on** (`PATCH` `{"state": "open"}`) and **Dismiss**
  (`{"state": "dismissed"}`). Open: owner and team pickers (`PATCH` `owner_id`, `team_id`),
  title edit, **Dismiss**. Dismissed/resolved: **Reopen** (`{"state": "open"}`).
- Tickets: **Add tickets** (`POST /incidents/{id}/tickets` `{ticket_ids}`), remove one
  (`DELETE /incidents/{id}/tickets/{ticket_id}`).
- **Update customers**: a text box. First `POST /incidents/{id}/update` `{text}` (no
  `confirm`) → `{customers}`: show "This goes to N customers" and a confirm button that sends
  `{text, confirm: true}` → `{sent, skipped, failed[]}`. Show the counts; list failures with
  their ticket and message. 429 when the bulk budget is used up.
- **Resolve**: a dialog with "Also resolve its N open tickets" and an optional last update.
  `POST /incidents/{id}/resolve` `{resolve_tickets, final_update?}` →
  `{incident, update, tickets_resolved, failed[]}`. 422 when tickets need a resolution
  receipt (nothing was done): show the sentence.
- Show `customer_update` (the last update) and `updates_sent`.

## 3. On the ticket page

- `GET /tickets/{id}/incident` → `{incident: {id, name} | null}` (`name` is the label). For
  everyone who can read the ticket: a banner "Part of INC-12" linking to the incident page
  (the link only for Admins and Supervisors).

## 4. Notifications

- New kind `incident` ("INC-12 suggested: …"). Its `ticket_id` is one of the incident's
  tickets; open the incident list's Suggested tab instead.

## 5. Settings (Admin): Settings › Service › Incidents

- `GET`/`PUT /incident-settings` `{threshold (3-1000), window_minutes (10-1440)}`.

## 6. Webhooks settings

- The event picker gains `incident.created`, `incident.updated`, `incident.resolved`.
