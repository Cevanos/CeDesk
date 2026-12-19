---
title: Map custom fields and companies
slug: map-custom-fields
topic: imports
order: 9
summary: Decide what happens to each custom field from your old help desk before the import, and see what comes over with companies and agents who have left.
status: draft
updated: 2026-12-14
who: Admins
plan: All workspaces
routes:
  - POST /api/v1/imports/connections/{connection_id}/dry-run
  - POST /api/v1/imports/connections/{connection_id}/run
  - GET /api/v1/companies/{company_id}
related:
  - imports/import-from-another-help-desk
  - imports/import-from-freshdesk
---

When the old help desk tells CeDesk about its custom fields (Zendesk and Freshdesk do), the dry run lists every one of them. CeDesk never changes a value into another kind without asking you.

> **Who can do this:** Admins.

## Read the field list

Run a **dry run**. Each field shows one of these:

| What you see | What it means |
|--------------|---------------|
| **Built in** | CeDesk maps it itself, such as status or subject. |
| **Ready** | It fits a CeDesk field of the same kind. It comes over as it is, unless you pick **Skip**. |
| **Needs your choice** | It does not fit exactly. Pick one of the choices shown. |
| **Not supported** | CeDesk has no field like it. Pick **Keep as text** or **Skip**. |
| **No room** | Your workspace already has 50 fields of that kind. Pick **Skip**, or delete a field you do not use. |

Common choices:

- A **checkbox** on tickets: keep it as a **Yes/No** list, as **text**, or skip it.
- A **date** on tickets: keep it as **text**, or skip it.
- A **multi-select**: keep it as **text** (values joined with commas), as **ticket tags**, or skip it.

You cannot start the import while any field still needs a choice.

## What CeDesk creates

CeDesk makes only the customer and company fields you approved. If you already have a field with the same name, CeDesk uses it when it is the same kind. If it is another kind, CeDesk leaves yours alone and makes a new field ending in `_src`.

Running the import again uses the same fields. It never makes them twice.

## Values that do not fit

A value that does not fit its field (a word in a number field, an option your field does not have) is not lost. CeDesk counts it in the run report and keeps it as text:

- for a customer, in a note on the customer;
- for a company, at the end of its description;
- for a ticket, in the ticket's **source_rejected** detail.

## Companies

Companies come over with their web domains, description and the custom fields you approved. If a company is already in CeDesk, CeDesk only fills what is empty. It never replaces what you wrote.

## Agents who have left

Replies keep the name of the agent who wrote them. If a ticket was assigned to someone who is not a CeDesk user, the ticket shows who it was (**source_assignee**). CeDesk never makes them a user.

## Troubleshooting

| What you see | Why | What to do |
|--------------|-----|------------|
| "Decide what happens to these fields" | A field needs your choice. | Pick a choice for each field named. |
| The run stopped before importing anything | A field was added in the old help desk after your dry run. | Run the dry run again and pick a choice for it. |
| Values counted as not fitting | They do not match the field's kind or options. | Check them in the note, then fix them by hand. |
