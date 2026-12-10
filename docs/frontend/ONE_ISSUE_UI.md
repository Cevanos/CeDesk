# Request: one customer, one issue (screens for the front end)

For the front-end developer. The API is done and tested (differentiator #1); this is the
screens. The exact fields are in `docs/api/openapi.json` and the entry "2026-11-25: One
customer, one issue" in `docs/api/CHANGELOG.md`. Regenerate `src/lib/api/schema.d.ts` from
the new `openapi.json`. All routes are under `/api/v1`. Errors carry a readable sentence in
`error.message`: show it as it is.

## 1. Possible duplicates (ticket page, side panel)

- `GET /tickets/{id}/possible-duplicates` → `{window_days, suggestions[]}`. Each suggestion:
  `id`, `label` (T-1042), `subject`, `status`, `channel`, `created_at`, `assignee_name`,
  `team_name`, `score`, `reasons[]` (e.g. "same order #8392", "also wrote by phone").
- Show a small card **Possible duplicates** only when the list isn't empty (at most 5). Each
  row: label, subject, channel icon, the reasons as chips. Buttons:
  - **Link**: the existing `POST /tickets/{id}/links` with `{ticket_id}`.
  - **Merge**: the existing merge (`POST /tickets/{other}/merge` with `{into}`); say it can
    be undone for 30 days.
  - **Not a duplicate**: `POST /tickets/{id}/possible-duplicates/{other_id}/dismiss` (204).
    Remove the row. Light agents get 403: hide the button for them.
- Refresh the card after any of the three.

## 2. Undo merge (on a merged ticket)

- A ticket with `merged_into_id` set shows **Undo merge** next to "Merged into T-…".
- `POST /tickets/{id}/unmerge` → the ticket (like `GET /tickets/{id}`). Go to it.
- 409 with a sentence when it can't be undone (not merged, older than 30 days, made before
  undo existed, a customer erased, the other ticket merged again). Show the sentence.

## 3. The issue view

- Show an **Issue** tab when the Related card (`GET /tickets/{id}/related`) has any link,
  child or merged-from ticket.
- `GET /tickets/{id}/issue?limit=50&cursor=…` → `ticket_id`, `status` (open, pending,
  resolved), `owner {id, name}`, `tickets[]` (oldest first; `relation`: this, linked,
  child, merged), `messages[]` (newest first; each with `ticket_label` and `channel`),
  `next_cursor` (null on the last page).
- Layout: a header with the status and owner; the tickets as chips (click opens one); the
  timeline, each message tagged with its ticket label and channel. "Load older" uses
  `next_cursor`.
- **Change owner**: `PUT /tickets/{id}/issue/owner` with `{assignee_id}` (null unassigns)
  → the issue again. 403 when the caller may not change one of the tickets (nothing changed);
  422 when every ticket is resolved or the person can't be assigned.

## 4. Setting (Admin)

- `GET`/`PUT /triage-settings` gain `duplicate_window_days` (1-30, default 7). In
  **Settings › Service › Topics & redaction** add **Look back for duplicates (days)**.
  Leaving it out of the PUT keeps the current value.
