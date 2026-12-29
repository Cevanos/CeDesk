---
title: Import tickets from a CSV file
slug: import-from-a-csv-file
topic: imports
order: 3
summary: Bring tickets in from a spreadsheet, with one row per message.
status: draft
updated: 2026-11-24
who: Admins
plan: All workspaces
routes:
  - POST /api/v1/imports/csv
related:
  - imports/plan-your-move
---

Use a CSV file when your old help desk is not on the list, or when you only have an export. To import customers alone, see [Import customers from a CSV file](../customers/import-customers-from-a-csv-file.md).

> **Who can do this:** Admins.

## Prepare the file

Save it as UTF-8 CSV, up to 25 MB and 500 columns. Each row is one message. Rows with the same ticket_id form one ticket. Type the column names exactly as written here, with a header row.

Required columns:

| Column | What it holds |
|--------|---------------|
| ticket_id | Any value that groups messages of one ticket, up to 200 characters. Uploading the file again updates the tickets it brought; a ticket_id already used by another customer's imported ticket is left out and named in the report. |
| subject | The ticket's subject. |
| requester_email | The customer's email. |
| message_from | customer, agent or note. |
| message_body | The text. |
| message_created_at | When it was written, in ISO 8601, such as 2026-11-24T10:30:00Z. |

A time with no offset, such as 2026-11-24 10:30:00, is read as UTC, and the dry run warns how many there are. Add the offset (2026-11-24T10:30:00+02:00) to keep local times right. This applies to ticket_created_at and resolved_at too.

Each column name may appear only once. Names are matched ignoring case and spaces, so Ticket ID and ticket_id count as the same column.

Optional columns: status, priority, channel, team, tags (separate with a semicolon), ticket_created_at, resolved_at, requester_name, assignee_email, csat_score, csat_comment, message_id, author_name, author_email, and field.<key> for a ticket field.

## Import

1. Go to **Settings › Channels › Imports** and select **New import**, then **CSV file**.
2. Upload the file.
3. Run a dry run, check it, then import.

Rows that cannot be read are listed as warnings and left out. They never stop the import. The file is deleted when the run ends. Sync is not possible for a CSV file.

## Check it worked

Tickets from the file appear in **Tickets**, tagged as imported from CSV. You can filter by that.

## Troubleshooting

| What you see | Why | What to do |
|--------------|-----|------------|
| The file is too big | It is over 25 MB. | Split it into several files. |
| Rows are left out | A required column is empty or a date is not ISO 8601. | Fix those rows and import again. |
| Times are off by some hours | The times have no offset, so they were read as UTC. | Add the offset to each time and import again. |
| Two columns have the same header | A column name appears twice (ignoring case and spaces). | Rename or remove one of them. |
| Tickets are unassigned | The assignee_email is not a member. | Invite them first. |
