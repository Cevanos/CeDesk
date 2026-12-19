---
title: Import from Freshdesk
slug: import-from-freshdesk
topic: imports
order: 8
summary: Connect Freshdesk with a service account's key, see what the key can read, map your own ticket statuses, and import.
status: draft
updated: 2026-12-14
who: Admins
plan: All workspaces
routes:
  - POST /api/v1/imports/connections
  - GET /api/v1/imports/connections/{connection_id}/discover
  - POST /api/v1/imports/connections/{connection_id}/run
  - POST /api/v1/imports/connections/{connection_id}/credentials
related:
  - imports/import-from-another-help-desk
---

CeDesk reads your Freshdesk account with an API key. It never writes to Freshdesk.

> **Who can do this:** Admins.

## Make a key for the import

Use a Freshdesk **service account**. A service account does not sign in and does not use a paid seat.

1. In Freshdesk, go to **Admin › Agents › Service accounts** and make one for the import.
2. Give it a role that can only **read** tickets, contacts, companies and the knowledge base. It does not need administrator rights.
3. Copy its API key.
4. When the import is done, delete the key in Freshdesk.

You can also use your own agent's API key (**Profile settings**). CeDesk accepts it, but warns you: the key can do everything you can do.

## Connect and check the key

1. Go to **Settings › Channels › Imports**, select **New import**, and choose **Freshdesk**.
2. Enter your Freshdesk account name (the `acme` in `acme.freshdesk.com`) and paste the key.
3. CeDesk checks the key and shows:
   - **Whose key it is**: a service account (recommended), a person's agent account, or unknown.
   - **Administrator rights**: CeDesk warns you if the key has them.
   - **What it can read**: tickets, archived tickets, contacts, companies, agents, groups, the knowledge base, saved replies, and the ticket, contact and company fields. CeDesk names anything Freshdesk refused. That data is **not imported** until the key can read it.

CeDesk only reads. It never refuses a key that works.

## Map your own ticket statuses

Freshdesk lets you add your own ticket statuses, such as "Waiting on customer". CeDesk does not guess what they mean.

1. Open the import. CeDesk lists each status you added.
2. For each one, pick **Open**, **Pending** or **Resolved**.

You cannot start a ticket import while any status is unmapped. If someone adds a status in Freshdesk after you mapped them, the run stops before it imports anything and names the new status. Map it, then start again. A sync that is keeping CeDesk up to date stops in the same way.

The key must be able to read the **ticket fields**: that is where Freshdesk lists your statuses. If it can't, CeDesk refuses the ticket import rather than import your own statuses as Open.

## What comes over

- **Customers**: their main email, name, phone and company. Their other email addresses are added to the same customer. If another customer in CeDesk already has one of those addresses, CeDesk leaves it with that customer and counts it in the run report. It never merges two customers.
- **Customer fields** you added in Freshdesk are kept with each customer.
- **Tickets** with all their conversations, notes, attachments and satisfaction ratings.
- **Replies by agents who have left**: they keep the agent's name. CeDesk never makes them a CeDesk user. If Freshdesk no longer knows the agent at all, they show as "Former agent".

## Check it worked

The run shows as finished. The run report lists anything not imported and why.

## Troubleshooting

| What you see | Why | What to do |
|--------------|-----|------------|
| "Freshdesk refused this key: companies" | The key's role cannot read companies. | Customers are imported without their company. To bring companies, give the service account's role read access, then give the connection the key again. |
| "Freshdesk refused this key the ticket fields" | The key's role cannot read ticket fields, so your own statuses can't be checked. | Give the service account's role read access to ticket fields, then give the connection the key again. |
| "Map every custom ticket status before importing" | A status you added in Freshdesk has no mapping. | Pick Open, Pending or Resolved for it. |
| "This key belongs to a person's agent account" | You used your own key. | It works. A service account's key is safer. |
| Other email addresses counted as conflicts | Another customer in CeDesk already has them. | Check the two customers. Merge them by hand if they are the same person. |
