---
title: Import a Zendesk export
slug: import-a-zendesk-export
topic: imports
order: 7
summary: Bring tickets, comments and customers over from the files of a Zendesk JSON export, with no Zendesk password or token.
status: draft
updated: 2026-12-14
who: Admins
plan: All workspaces
routes:
  - POST /api/v1/imports/uploads
  - GET /api/v1/imports/uploads/{upload_id}
  - POST /api/v1/imports/uploads/{upload_id}/complete
related:
  - imports/import-from-another-help-desk
  - imports/go-live-checklist
---

Use this when you'd rather not give CeDesk a Zendesk API token, or when your Zendesk account has been closed and you only have its export. It is off unless your server turns it on (`CEDESK_IMPORT_ZENDESK_EXPORT`). The screens for it are still being built: until then it is done through the API routes listed here.

> **Who can do this:** Admins.

## Export from Zendesk

In Zendesk Admin Center, open **Account › Tools › Reports** and request the full **JSON** export of tickets. Also export **users** and **organizations** the same way. Zendesk emails a link to a ZIP file. Upload the ZIP as it is, or the files inside it.

Optional files that make the import better:

| File | What it adds |
|------|--------------|
| Groups (`/api/v2/groups.json` saved as a file, or a CSV with `id,name`) | Group names for the team mapping, instead of numbers. |
| Ticket fields (`/api/v2/ticket_fields.json` saved as a file) | Custom field names and dropdown labels, instead of numbers. |

CeDesk recognises each file by what it holds, not by its name.

## What you see before importing

When the upload is complete, CeDesk reads every file once and shows a report: how many tickets, comments, private notes, users, agents, organizations, groups, tags, custom fields and attachments the files hold; the date range; the statuses and priorities; and anything it can't use. Nothing is left out silently: every record it skips is counted and named in the report.

The upload is refused when there is no tickets file, a file is not valid JSON or not UTF-8, a file was cut off, or the files come from more than one Zendesk account. The message names the file and the line.

## What is imported

- Each ticket with its Zendesk number, subject, status, priority, requester, assignee, group, tags, custom fields, type, dates and satisfaction rating.
- Each comment in order, with its author and time. Private comments become internal notes: customers never see them.
- Zendesk end-users become customers. Zendesk agents and admins are never made CeDesk members and never get a seat or an invitation: their messages keep their name, and are linked to a CeDesk member with the same email when there is one.

## What needs your attention

- **Tickets without comments.** Zendesk leaves the comments out of a ticket bigger than 1 MB. Such a ticket is imported with its subject, first message and details, marked incomplete, and listed in the run's failures. You must accept it, with a note, before you can sign the import off.
- **Attachments.** Files are downloaded from Zendesk without any password. If your Zendesk requires sign-in to open attachments, each file is kept as a link on its ticket, and the ticket is marked incomplete. Files linked anywhere but Zendesk's own file addresses are never downloaded.
- **Help Center articles and macros** aren't in Zendesk's exports. Connect with an API token to bring them over.
- **Deleted tickets** are skipped and counted.
- **One Zendesk account per workspace.** If this workspace already has data from another Zendesk account, the import is refused before anything is written. Use a separate workspace for the second account. Importing the same account again, by export or by API token, is fine: nothing is duplicated.
- **XML exports** aren't read yet. Use the JSON export.

## Run it again

Importing the same export twice, or an export after an API import of the same account, creates nothing twice: records already imported are matched by their Zendesk numbers. A run that stops part way picks up where it left off.
