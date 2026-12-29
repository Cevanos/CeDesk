# CeDesk API changelog

`openapi.json` next to this file is the API as served (`uv run cedesk openapi`). Every
route is under `/api/v1`. Breaking changes only come in v2 (md 2B). Newest first.

## 2026-12-29: Limits and email proof (behaviour change)

Migration `0139_email_address_proof`: `hd_email_address.ownership_proved_at`,
`email_address_directory.proven`, `hd_email_out.automatic`. Addresses that exist when it runs
count as proved.

- **JSON bodies over 1 MB** are answered `413 TooLarge`, before they are read whole. File
  uploads, incoming email and signed webhooks keep their own limits.
- **`GET email-addresses`** has two new fields: `ownership_proved`, and `needs_proof` (true
  when the server is open for sign-up and the address isn't proved: it receives no email
  yet). `POST email-addresses/{id}/forwarding-check` proves it once the check comes back. For
  this, the server's own sender sends the check.
- **Campaigns** need a proved From address.
- **Password links and security alerts** are always sent by the server's own sender. Set
  up the server's email (`CEDESK_MAIL_FROM_ADDRESS`, `CEDESK_SMTP_*`) before you update.
- **Email addresses** with characters that don't belong in one (`=?`, spaces, line breaks) are
  refused with `422`.
- **Incoming email** whose sender fails DMARC only joins a ticket it answers by Message-ID,
  not by `[T-1001]` in the subject. People in CC of an email matched by that number only are
  not added to replies; the ticket says so.
- **CSV imports** take up to 500 columns.
- **Webhooks**: the whole delivery, with its DNS lookup, must fit in the time limit. A
  compressed answer is not unpacked for the log. Many due deliveries of one webhook take turns
  with the others.
- **Rule replays** may take a few passes more: each pass has a time limit.
## 2026-12-28: Files on the public web form (additive)

**Migration 0138** (`hd_portal_settings.web_form_files`, **off** by default). No file can be
sent on this form until an Admin turns it on.

- `GET/PUT /portal-settings` gain `web_form_files`. A PUT without it keeps the saved value.
- `POST public/{workspace}/form/with-files`: the web form as `multipart/form-data`, with up
  to 5 `files` (10 MB each, 20 MB together). Images, PDF, text, CSV, log and Office files
  only, and the content must match the name. A workspace takes at most 60 files or 100 MB
  an hour this way.
- `GET public/{workspace}/form` also returns `files`: whether they can be attached
  (`web_form_files`), the limits and the allowed extensions.
- The portal's form with files is read by a stricter multipart parser: a body without its
  closing boundary is now refused (422).

## 2026-12-28: Swagger moved to `/api/docs`

The interactive API docs are at `/api/docs`. `/docs` on a server is now the help articles.
`/openapi.json` stays where it was. Update `deploy/Caddyfile` together with the API, then
reload it: `docker compose up -d --force-recreate caddy`.

## 2026-12-28: API keys can expire and be rotated; AI agents can retry safely

Migration 0137 (one new column). Existing keys keep working as before.

- `POST /api-keys` takes an optional `expires_in_days` (1 to 3650). `GET /api-keys` and the
  answer have `expires_at` (null: works until revoked). An expired key answers 401.
- New: `POST /api-keys/{id}/rotate` gives a key a new secret, shown once; the old one stops
  at once. Only the Admin who made the key, signed in. Optional `expires_in_days`.
- `POST /agent/tickets/{id}/proposals` and `POST /agent/tickets/{id}/action-requests` take an
  `Idempotency-Key`: a repeat returns the first result with `Idempotent-Replayed: true`.
- Versioning: at least 90 days' notice before anything in v1 is removed.

## 2026-12-22: AI Triage fixes (behaviour change)

No migration and no API shape change.

- Passwords, government IDs and bank accounts CeDesk detects are removed from ticket text
  before it goes to AI (drafts, summaries, triage, duplicates, translation, learning
  examples). `GET agent/tickets` and `agent/tickets/{id}` return them removed too, in the
  subject and messages. What is stored on the ticket does not change.
- `POST messages/{id}/redact` marks the ticket's ready draft stale, and a stale draft no
  longer stops a new one being written.
- `GET tickets/{id}/agent-suggestions` lists available agents first, and an unavailable
  agent's first reason says why.
- Assignment and agent suggestions use the workspace's "required skills" threshold.

## 2026-12-21: Similar-ticket searches are not AI actions (behaviour change)

No migration and no API shape change.

- Opening a ticket's similar tickets no longer adds an entry to `GET ai/actions` or its CSV
  export, a proposal on `GET tickets/{id}/triage`, an item in `POST ai/triage/undo-bulk`, or a
  count in the briefing and the weekly summary. Earlier searches are hidden too. The call is
  still recorded and counted as AI usage.

## 2026-12-20: Suggest a reply names its agent

- `POST /tickets/{id}/draft` takes an optional body `{"agent_id": "<uuid>"}`: the Cevanos
  AI agent that writes the draft when the ticket did not come from a Cevanos chat (a chat's
  own agent still writes its draft). Without it, Cevanos uses the workspace's only published
  agent, and a workspace with several refuses (409 `cevanos_refused`, `agent_id_required`).
  The console sends the agent it is in. No body works as before.

## 2026-12-20: AI fixes

- `GET /ai/outcomes` and `GET /help-center/search-misses` take a bare date in `from`/`to`
  (`2026-11-10`, read as UTC midnight) instead of failing with a 500.
- `GET /ai/actions`: a plain AI call (summary, improve, translate, draft, ask, ...) now has
  its feature as its `kind`, as documented, instead of `ask`. Rows logged before keep `ask`;
  `feature` names them either way.
- The weekly AI summary: a regenerate is asked again every hour for 24 hours from the
  regenerate, as a first summary is, instead of being given up on at the next pass.

## 2026-12-18: HubSpot: a customer's additional email addresses are imported

No migration, no API change. A HubSpot contact's additional emails (`hs_additional_emails`)
are imported as the contact's other addresses, so mail from one of them lands on the same
customer. One that belongs to another contact is left there and counted as an alias conflict.
Customers already imported are not updated.
Zendesk is not changed: its API documents no bulk way to read a user's other addresses.

## 2026-12-18: AI Triage, Phase 1 (additive)

Migration `0132_ai_triage`: tables `hd_ai_triage` (one row per run), `hd_triage_intent`,
`hd_triage_feedback`; new columns on `hd_triage_settings`, `hd_ticket` (`triage_state`,
`ai_intent`, `ai_urgency`, `emotion`, `emotion_intensity`, `set_by`, ...) and `hd_ai_job`
(`payload`). Off by default; needs a Cevanos connection. Contract:
`docs/developers/11-ai-triage-contract-v1.md`.

- New: `GET/PUT /ai/triage/settings`, `GET /ai/triage/stats` (Manage AI); `GET/POST /triage/intents`,
  `PATCH/DELETE /triage/intents/{intent_id}`; `GET/POST /tickets/{ticket_id}/triage`,
  `POST /tickets/{ticket_id}/triage/feedback`.
- `GET /tickets` rows add `triage_state` (default `none`), `ai_intent`, `ai_urgency`, `emotion`,
  `emotion_intensity`, `set_by`; new list filters `ai_intent`, `topic`, `ai_urgency`,
  `sentiment`, `emotion`, `language`, `triage_state`, `type_id`.
- Rules: new event `ai_triaged` and conditions `ai_intent_in`, `ai_category_in`,
  `ai_urgency_in`, `ai_emotion_in`, `ai_confidence`, `ai_no_reply_needed`, `topic_in`,
  `language_in`, `priority_in`, `type_in`, `team_in`, `tag_in`. AI conditions are refused on
  `created`. `ai_triaged` is not a workflow trigger.
- AI features (`/me` `ai_features`): new key `triage`.
- Server setting `CEDESK_AI_TRIAGE_AUTOMATIC` (default false): whether a workspace may pick
  Automatic.

## 2026-12-18: A bad attachment link is the Admin's choice, not a crash

No migration. Additive. An attachment link that is not a web address at all (`https://[x`)
used to make the upload check, or a run, fail with a 500. Now:

- `POST /imports/uploads/{id}/complete` takes an optional body `{"accept": ["<code>"]}`. No
  body is the same as before. A code that is not offered as acceptable answers 422.
- An entry in `problems` may carry `code` and `acceptable`. For Zendesk and Intercom exports
  whose attachment links are not web addresses, the check answers 422 with
  `code: "bad_attachment_links"`, `acceptable: true`. Calling `complete` again with
  `{"accept": ["bad_attachment_links"]}` continues: the links stay as plain text on their
  tickets and are not copied; the check reports them as a warning.
- Use a new `Idempotency-Key` for the call that adds `accept`: a key is tied to its body.
- API sources need no choice: such a link is kept as a link and shown in the run report.

## 2026-12-17: Import fixes, second batch (behaviour change)

No migration and no API shape change. New report counters: `tag_renamed`, `tag_dropped`,
`stage_unknown`, `archived_no_rating`, `archived_no_resolved_at` (losses) and
`closed_at_source` (sync counts).

- Worker: each workspace with imports or syncs due gets a share of every pass, so one long
  import no longer holds up other workspaces.
- An import the source keeps rate-limiting fails after 24 hours with a clear message and can be
  resumed. Starting or resuming is refused (409) while another connection to the same account
  is importing or syncing.
- New credentials are checked by the account's address or stable id; when CeDesk can't tell
  which account they reach it refuses them. Help Scout no longer refuses another user of the
  same account.
- A sync no longer changes a ticket merged in CeDesk: its new messages, and a rating the
  survivor lacks, go to the ticket it was merged into. A ticket the source marks spam, trashed
  or deleted (Zendesk, Gorgias; Help Scout spam) is resolved with a line saying why, and its
  SLA due time is cleared. A sync that gave up after 24 hours of rate limits starts afresh on
  its next look.
- Zendesk: a first message imported without its id (comments unreadable) isn't added twice
  later. Only messages an import kept without an id are matched, each once: a note or reply
  written in CeDesk is never taken for a source message.
- Tags in other scripts are no longer dropped: accents are removed (café → cafe), a tag CeDesk
  can't hold gets a short stable code (`tag-1a2b3c4d`), and two long tags stay separate. A
  field name over 40 characters gets the same key on every ticket. These rules apply to runs
  started from now on: a run or sync started before keeps its old names, so its tag and field
  mappings and field decisions still match, and a new run reuses a contact or company field
  an earlier import made under its old name. A new run over tickets imported before renames
  their changed tags and fields once, with an "Updated from" line. A run's `options` now
  carry `names`, the naming rules it uses.
- AI mapping suggestions work with over 1,000 groups (or 1,000 teams, 500 ticket fields); the
  rest are mapped by hand.
- HubSpot: the ticket description is no longer shown as the customer's words (a copy of the
  first email is dropped; other text is an internal "Ticket description" note); inbox comments
  on email tickets are imported; the requester is the contact who sent the first email (or one
  labelled primary); a stage HubSpot no longer lists is resolved when the ticket has a closed
  date, else open, and counted.
- Zoho Desk: Canada, Saudi Arabia, UK and China data centres can connect (hosts from Zoho's
  documentation, not yet tried on a live account). A public comment by the customer is a
  customer message.
- Freshdesk: archived tickets don't ask for a rating the archive can't give, so a refusal can't
  turn ratings off for the whole run; a missing rating or resolved date is counted.
- Help Scout: a record deleted or merged during an import no longer makes the next page skip one.
- Intercom: text sent with an assignment is kept as an internal note that starts "Sent with
  an assignment in Intercom (may have been a reply to the customer):", since Intercom doesn't
  say whether it reached the customer. A ticket that is also a conversation no longer shows
  its first message twice; the preview warns its count may be high.

## 2026-12-17: One Zendesk account per workspace, API connections included

No migration. `POST /imports/connections/{id}/run` on a Zendesk API connection now answers
409 when the workspace already holds data imported from a different Zendesk account by
another API connection, as it already did when that data came from an export. Before, two
API connections to different Zendesk accounts were not compared, and their tickets with the
same number were taken for one ticket. A second connection to the same account is still
allowed. A workspace that already imported two Zendesk accounts by API gets the 409 on its
next run of either.

## 2026-12-17: Help desk sign-in: the app finishes the connection (breaking for the app)

No migration. A consent link from `POST /imports/oauth/{source}/start` sent to someone else
could connect that person's Help Scout, HubSpot or Zoho Desk account to the sender's
workspace, because the callback saved the connection with no sign-in. Now:

- `GET /imports/oauth/{source}/callback` saves nothing. It redirects to
  `<app_url>/settings/imports?import_oauth=finish&source=<source>[&connection=<id>]#state=...&code=...[&location=...]`
  (or, as before, `import_oauth=expired` or `denied`).
- New `POST /imports/oauth/{source}/finish` (Admin): `{state, code, location?}` from that
  fragment, signed in. Answers `{result, connection_id}` with the results the redirect used to
  carry, plus `wrong_member`: the link was started by another member or in another workspace,
  and nothing is saved. A member who lost Admin answers 403. A code works once: sending it
  again answers `refused`.
- The app must handle `import_oauth=finish`: post the fragment, clear it from the address bar,
  then show `result` as before.

## 2026-12-17: Import fixes (behaviour change)

No migration and no API shape change. Data already imported doesn't change.

- Restricted help articles (Zendesk, Freshdesk, Zoho, Help Scout) are imported as drafts.
- With card redaction on, `full-message.txt` has card numbers removed too.
- A sync no longer unassigns a ticket, or removes its team, for a person or group CeDesk
  doesn't know.
- A CSV with a quote that is never closed, or with a column twice, is refused. NUL characters
  are removed. A requester without a usable email gets a contact of their own per ticket.
- A team deleted during an import no longer stops the run; a broken file link is kept as a link.
- `sync/stop` on a failed run deletes the stored credentials, so it can't be resumed. They
  stay if a later run is using the connection. Another failed run on that connection then
  can't be resumed either.
- Zendesk tickets take their solved time. Help Scout replies under review aren't imported,
  hidden ones are notes. Gorgias messages lose the quoted thread (forwards keep it), and
  ones that failed to send are notes.
- Card numbers are removed from imported rating comments when redaction is on. A rating of
  an erased customer is never written over.
- Imported again: a link to a ticket imported since is added (a removed link stays removed;
  tickets imported before this change get none) and a changed rating is updated. The report
  counts field values left out because two fields were mapped to one.

## 2026-12-17: Replies on imported tickets are emailed (behaviour change)

No migration and no API shape change.

- A reply (agent, scheduled, automatic or AI) on an imported ticket of any channel is now
  emailed to the customer, with the portal link. So is a reply on a ticket split from an
  imported or web form ticket. Replies written earlier are not sent. The emailed files limit
  applies to these replies too.
- Not emailed, with a system line on the ticket: a customer who is erased or has no email
  address, and an Intercom ticket the customer never wrote on.
- A reply to an old help desk email picks among same-subject imported tickets by its numbers:
  the old ticket number written as `#2222` or an order number decides, and a ticket whose subject
  carries a different number is left out.
- CSV imports: a status word CeDesk doesn't know is now listed in discovery's `statuses` and
  must be mapped in `status_map` before a run with tickets can start (it used to import as
  open).
- Help Scout forwards are imported as internal notes. Already imported ones don't change.

## 2026-12-17: SLAs on imported tickets start when the customer writes again

Migration `0131`. A ticket imported from another help desk now has `sla: null` until its
customer sends a new message to CeDesk (email, portal, chat or API; a plain thank-you on a
resolved ticket doesn't count); until then `GET /tickets/{id}/sla-explanation` is 404. The clocks count from that message, so an already answered
ticket runs its resolution clock and an unanswered one its first-reply clock. From then on it
gets breach alerts and counts as breaching. SLA met % and average times still leave imported
tickets out, and auto-close and time-based rules still skip them. Messages brought in by
running an import again don't start a clock. On deploy, an unresolved imported ticket whose
customer already sent an email or portal reply starts from the first of them (older portal
replies don't record their writer, so those start at the next message). Merging a
ticket with a running SLA into one without gives it that SLA; undoing the merge takes it back.

## 2026-12-16: A customer's email address can be changed (additive)

No migration. New `PUT /contacts/{contact_id}/email` with `email` and `keep_old_address` (both
required). Needs the right to merge customers, and a role that isn't limited to one team. `true`:
the customer changed address, and the old one stays on them as another address. `false`: the old
address was wrong; it is dropped, rating links already mailed for their tickets stop working, and
ticket emails still waiting go to the new address (surveys and transcripts are not sent). Either way their portal sign-ins and unused
codes end, queued campaign emails are skipped and an unsubscribe follows to the new address.
409 when another customer has the address (`details[0].contact_id`: offer a merge). Also: a
bounce of a customer's extra address no longer keeps them out of campaigns.

## 2026-12-16: Connect Help Scout, HubSpot and Zoho Desk with their sign-in page (additive)

No migration. An Admin can now connect Help Scout by approving CeDesk's own Help Scout app on
Help Scout's sign-in page, instead of creating an app and pasting its id and secret.

- `GET /imports/oauth`: per source (`helpscout`, `hubspot`, `zoho`), whether it can be connected
  this way on this server, and why not. Off until the server sets
  `CEDESK_IMPORT_<SOURCE>_CLIENT_ID` and `_CLIENT_SECRET`.
- `POST /imports/oauth/{source}/start` (Admin): `{connection_id?, settings?}` returns
  `{authorize_url}` (works 15 minutes). With `connection_id`, an open connection is reconnected:
  new tokens, and they must reach the same account.
- `GET /imports/oauth/{source}/callback`: opened by the vendor, not by an app. Redirects to
  `<app_url>/settings/imports?import_oauth=<result>&source=<source>&connection=<id>`; results:
  connected, denied, expired, refused, wrong_account, account_taken, pick_org,
  unsupported_region, try_again, unavailable.
- A connection made this way has `credentials_hint: null` (its tokens change on renewal). The
  tokens are encrypted like any credential and never returned.
- Help Scout connections (both ways) now keep the Help Scout account id (`companyId`): a
  workspace that already imported one Help Scout account refuses another (409 on connect, as for
  Intercom). Imported tickets now keep the Help Scout assignee's name in `source_assignee`.
- The legacy way (`POST /imports/connections` with `app_id` and `app_secret`) is unchanged.
- HubSpot: the same flow installs CeDesk's multi-account app on the portal with read-only scopes
  (`crm.objects.tickets.read`, `crm.objects.contacts.read`, `crm.objects.owners.read`,
  `sales-email-read`, `files.read`; optional calls, meetings, conversations). Tokens come from
  HubSpot's 2026-03 token API. HubSpot connections (both ways) keep the portal id: a second
  portal is refused (409). The assignee's owner name is kept in `source_assignee`. A private
  app token (`token`) still connects as before.
- Zoho Desk: the same flow with CeDesk's own Zoho client (`access_type=offline`). The data centre
  comes from the `location` Zoho sends back (us, eu, in, au, jp); CA, SA and UK answer
  `unsupported_region` until their Desk hosts are confirmed. An account with several
  organisations answers `pick_org`: start again with `settings.org_id`. Zoho connections (both
  ways) keep the organisation id: a second organisation is refused (409). The assignee's name is
  kept in `source_assignee`. The Self Client way (client id, secret, refresh token) still works.

## 2026-12-16: Upload parts no longer need `X-Content-SHA256` (additive)

No migration. `PUT /imports/uploads/{id}/files/{i}/parts/{n}`: the `X-Content-SHA256` header is now
optional. Browsers compute SHA-256 (`crypto.subtle`) only on secure pages (HTTPS or localhost), so
on a server reached over plain HTTP the front end couldn't send it and every upload failed before
a byte was sent. When the header is sent it is checked exactly as before (422 when it is not 64 hex
characters or doesn't match the bytes); left out, the part is kept under the hash the server
computes itself. Retries, the 409 for other bytes, `received`, and the whole-file `sha256` on
complete are unchanged. Without the header nothing checks that the bytes weren't changed on the
way, so clients that can hash (any HTTPS page) should keep sending it.

## 2026-12-15: Every system email has a designed HTML part

No schema or API change, and no word of any email changes: the plain-text part and the subject of
every email stay exactly as they were. The portal's sign-in code and "new reply" emails, the shared
ticket invite, the satisfaction survey (the five grades as one row of five links), the conversation
transcript, scheduled reports, security alerts, side conversations, the password reset and sign-up
code emails, and the address test and check emails now carry an HTML part in the same card layout as
ticket replies. The HTML of emails that hold a secret (codes, reset and rating links, transcripts) is
removed once the email is sent or fails, like its text, and is left out of the archive. A resent
bounced reply keeps its HTML.

## 2026-12-15: Automatic emails reach every customer; the email button follows the channel

No schema or API change. An automatic message (a rule's Send email, an auto-close notice) is now
emailed to the customer's registered address on every channel, not only on email and web-form
tickets (never on demo tickets or for an erased customer; a customer with no address gets a line on
the ticket). The portal's "new reply" email is skipped for such a message, so there is one email.
In ticket emails the button is "Reply by email" (to the support address, ticket label in the
subject) on email and web-form tickets, and "View conversation" (the portal) on the others.

## 2026-12-15: Customers can attach files in the portal (additive)

**Migration 0130** (`hd_portal_settings.customer_files`, on by default).

- New `POST /portal/tickets/with-files` and `POST /portal/tickets/{id}/messages/with-files`
  (`multipart/form-data`): the same fields as the JSON routes plus up to 5 files in `files`
  (10 MB each, 20 MB together; programs and scripts such as `.exe` and `.js` are refused; 30 files
  per customer per hour). Nothing is saved when a file is refused: 403 (switched off or view-only),
  413 (form over about 21 MB), 422 (the file, with the reason), 429 (`Retry-After`). The JSON routes
  are unchanged. A reply with a file is never treated as a thank-you, so it reopens a resolved ticket.
- `GET /portal/me` now also returns `files` (`enabled`, `max_files`, `max_file_bytes`,
  `max_total_bytes`, `blocked_extensions`).
- `GET/PUT /portal-settings` gain `customer_files`. A PUT without it keeps the saved value.

## 2026-12-15: Import fixes from the final pre-push review (no route or field changes)

- `POST /imports/rule-files/zendesk`: a file nested too deeply is a 422, not a 500. Entries
  that are not rules, and `sla_policies` in the file, are named in `sla_note`.
- Rule previews (`items[].original`, report lines): the target, headers and body of webhook
  and target actions are always `[removed]`. Freshdesk `subject is …` (an exact match) is
  refused instead of being broadened to "contains"; a Zendesk "requester replied" draft
  notes that CeDesk runs it only on Open or Pending tickets.
- Freshdesk: a key that can't read the ticket fields can't start a ticket import (custom
  statuses can't be checked). A key that can't read companies imports contacts without one,
  with a warning, as before Phase 5 (the run no longer stops). A sync stops, naming the
  status, when a status nobody mapped appears.
- Zendesk: a key that can't list organizations no longer stops the run. An API import is
  refused next to an earlier export whose account can't be told.
- Uploads: a ZIP's member count and directory size are checked before it is opened; a
  worker check that keeps failing goes back to `receiving` with a problem after 3 tries.
- Companies: values a company field can't hold are counted (`field_value_rejected`) and
  added once to a description the company already has.

## 2026-12-14: Big uploads are checked by the worker (import plan 1.F1)

- `POST /imports/uploads/{id}/complete`: an upload over 256 MiB is no longer read inside
  the request. It answers **202** with the new state `checking`; the worker reads every file
  (SHA-256 and the format's checks) and the client polls `GET /imports/uploads/{id}` until
  it is `complete`, or back to `receiving` with `problems`. Uploads up to 256 MiB are
  unchanged (checked in the request, 200 or 422).
- While `checking`, parts can't change (409) and the connection can't be used (409).

## 2026-12-14: Rules migration for Zendesk and Freshdesk (import plan Phase 7)

No migration. Nothing becomes a live rule: every path saves DISABLED Sandbox drafts.

- `POST /imports/connections/{id}/rules` now also works on a **Freshdesk** connection
  (automation types 1, 3, 4) and converts **Zendesk automations** whose timer is "hours since
  created" into `time_passed` drafts (other automations stay `report_only`).
- Items gain `kind` values `ticket_creation`, `hourly`, `ticket_update`, plus
  `compatibility` (`full`, `review`, `unsupported`) and `original` (the source rule's
  conditions and actions, credentials replaced by `[removed]`). The response gains
  `source_total` (= sum of `totals`). `sla_note` also says when a Freshdesk type was refused.
- New `POST /imports/rule-files/zendesk`: a Zendesk triggers/automations JSON file as the
  body (max 5 MB → 413, 2,000 rules), same conversion and preview. Admin only (403 first).
- An action holding a credential is refused ("contains a credential") on every source.

## 2026-12-14: Custom fields, company metadata, historical assignees (import plan Phase 5)

**Migration 0129** (company metadata). One new refusal (the field plan, below).

- `hd_company` gains `domains`, `description`, `attributes`; new table `hd_company_field`
  (same shape, limits and RLS as `hd_contact_field`). `CompanyOut` (every company route)
  gains `domains`, `description`, `attributes`.
- `POST /imports/connections/{id}/dry-run` gains `fields`: every custom field the source
  defines (Zendesk API and export, Freshdesk), with `status` (`builtin`, `exact`,
  `needs_choice`, `unsupported`, `over_limit`), `target_key`, `target_kind`, `allowed`.
- Run options take `field_plan`: `"entity:key" -> keep | text | select | tags | skip`.
  **New refusal:** a run with contacts or tickets is refused with 422 while a field from the
  last dry run needs a choice; a run that finds a new undecided field before its first page
  fails before anything is written. Sources without definitions are unchanged.
- The run creates only approved contact and company fields (reused when the key and kind
  exist; another kind gets `<key>_src`; never changed). Contact custom values are stored when
  the contact is created; company values fill only what's empty. Ticket values stay on the
  ticket as before, converted as approved (checkbox to Yes/No, multi-select to tags, ...).
- New loss keys: `field_value_rejected` (kept as text: contact note, company description,
  ticket field `source_rejected`), `field_skipped`.
- A new ticket whose source assignee isn't an active member keeps `source_assignee`
  (`"Name <email>"`). No member is ever created.

## 2026-12-14: Freshdesk service account and data completeness (import plan Phase 4)

No migration. Additive, except one new refusal (custom statuses, below).

- `ConnectionOut` gains `credential_kind` (`service_account`, `agent`, `unknown`; null when
  the source can't tell, today every source but Freshdesk), `credential_admin` (bool or
  null), `permissions` (`[{area, readable}]`, each area the import reads, probed with one GET)
  and `credential_notes` (warnings for the Admin). Set on connect and on new credentials.
  A personal or an admin key is warned about, never refused.
- `GET /imports/connections/{id}/discover` gains `statuses` (`[{code, label}]`): ticket
  statuses the Freshdesk account defines itself.
- `POST /imports/connections/{id}/run` (and the dry run) take `status_map`: a source status
  code -> `open`, `pending` or `resolved`. **New refusal:** a run with tickets is refused
  with 422 while a status from `statuses` is unmapped, and a run that finds a new unmapped
  status before its first page fails with a message naming it, before anything is written.
  Before, such tickets came in as open.
- Contacts: a source's other email addresses (Freshdesk, Gorgias, Help Scout, Zoho) are now
  saved as the contact's aliases. One already belonging to another contact is left there
  and counted under the new loss key `alias_conflict`; contacts are never merged.
- Freshdesk contacts keep their custom field values; a message by a deleted Freshdesk agent
  keeps the name Freshdesk has for them, or "Former agent" (counted under `author_unknown`).
  No member is ever created.
- The connection settings keys `credential_check` and `custom_statuses` are the server's:
  sent by a caller, they are dropped.

## 2026-12-14: The Zendesk export importer (import plan Phase 3, off by default)

No migration. Behind `CEDESK_IMPORT_ZENDESK_EXPORT` (default `false`) and
`CEDESK_IMPORT_FILE_UPLOADS`. Additive, except one new refusal (last item).

- `POST /imports/uploads` accepts `{"source": "zendesk", "format": "zendesk-export-v1"}`:
  Zendesk's full JSON export (tickets with comments, users, organizations; optionally groups
  and ticket fields), as NDJSON, JSON arrays, a saved API response, or one ZIP. While the
  setting is off this format is refused (422) like any unknown format.
- `UploadOut` gains `report`: the format's discovery report once the upload is checked
  (empty for formats without one).
- New loss keys in a run's `counts.losses`: `comments_absent` (tickets Zendesk exported
  without comments; each is also an `incomplete` failure), `author_unknown` (messages whose
  author isn't in the users file), `record_unsupported`.
- A Zendesk attachment the importer is refused (sign-in needed) now notes its ticket
  `incomplete` ("Files kept as links instead of copies") for the export importer. Other
  importers are unchanged: they never raise that reason.
- One Zendesk account per workspace, for now: a Zendesk run (`POST
  /imports/connections/{id}/run`) is refused with 409, and an export upload's completion with
  422, when the workspace already holds data imported from a different Zendesk account
  (only exports were compared with API connections at first; two API connections are
  compared too since 2026-12-17).
  Temporary: removed with account-scoped identity (import plan Phase 5).

## 2026-12-14: How long import connections keep credentials and files (import plan Phase 2)

No migration. Additive: nothing existing changes shape.

- `ConnectionOut` (every response that returns a connection, including an upload's
  `connection`) gains `credentials_stored`, `credentials_until`, `files_until`,
  `sync_warn_at` and `sync_extensions`. The dates are when the server closes the connection:
  7 days after the last change if never run, 48 hours after the last part for an upload never
  completed, 14 days after a failed run, a sync's maximum (90 days, or 7 days without a
  successful look). `null` while a run is in progress or nothing is stored.
- New `GET /imports/connections/{id}` (Admin): one connection with those fields.
- New `POST /imports/connections/{id}/extend-sync` (Admin, audited `sync_extended`): a syncing
  connection's maximum moves 30 days later. 409 when it isn't syncing, is closed or was
  extended 12 times.
- The worker's sweep runs in `report` mode by default (`CEDESK_IMPORT_LIFECYCLE`): it only
  audits `lifecycle_due`. In `enforce` mode it closes due connections: a `credentials_deleted`
  event with `detail.reason` (`unused`, `upload_abandoned`, `failed_expired`, `sync_stale`,
  `sync_max`, `finished`) and an `auto_closed` audit entry; a stopped sync also gets a
  `sync_stopped` event with the reason. `/close` and sync-stop behave as before.

## 2026-12-14: Uploaded export files (import plan Phase 1, off by default)

No migration. Behind `CEDESK_IMPORT_FILE_UPLOADS` (default `off`): while it is off every route
below answers 404. No export format is offered yet, so on a server today `POST
/imports/uploads` refuses every format; the routes are the shared machinery later formats use.
Admin only. Additive: nothing existing changes shape.

- `POST /imports/uploads` `{source, format, files: [{name, size}]}` (201): starts an upload.
  Its id is also its connection's id. Accepts `Idempotency-Key`.
- `PUT /imports/uploads/{id}/files/{i}/parts/{n}`: the part's bytes
  (`application/octet-stream`; every part of a file but its last is exactly `part_size`),
  with `X-Content-SHA256` (hex). The same bytes again: 200 with `replayed: true`. Other bytes
  for a received part: 409. Wrong checksum or length: 422. Over the part size: 413.
- `GET /imports/uploads/{id}`: the files, the parts that arrived (`received`), the problems;
  after a browser reload, send only the missing parts.
- `POST /imports/uploads/{id}/complete`: every part must have arrived; each file is read once
  (its SHA-256 and the format's checks). Without problems the upload is `complete` and its
  connection is discovered, dry run and run like any other. With problems: 422, kept on the
  upload. Accepts `Idempotency-Key`.
- `DELETE /imports/uploads/{id}` (204): abandons it; the parts are deleted and the connection
  closed. Again: 204.
- An upload still `receiving` is refused (409) by discover, dry run, run, the report and the
  rule import. Uploaded files can't keep syncing (`sync: true` is 422). Their parts are
  deleted when the run ends, or on `/close`, as a CSV file is.
- ZIP files are read in place: absolute paths, `..`, drive letters, links, encrypted and
  nested ZIPs are refused, as are members that expand too much (checked from the directory
  and again while inflating). XML with a DOCTYPE or entity declarations is refused. JSON
  records are at most 64 MiB and 200 levels deep.

## 2026-12-13: {{ticket.link}} placeholder

Replies (agents', macros, saved and scheduled replies), rule and workflow emails and
auto-close's notice can now use `{{ticket.link}}`: the customer's page for that ticket in the
portal (`<portal_url>/<workspace slug>/tickets/<ticket id>`, the same link as the portal's
"new reply" email), where they read and answer it after signing in with an emailed code.
It becomes "—" when no link can be made. Campaigns have no ticket, so it stays as written
there. Additive: no shape changes, only field descriptions.

## 2026-12-12: Time-passed rules

Migrations 0127 (resolved chats, from Cevanos) and 0128. A rule can run when time has passed
since a moment on the ticket, e.g. "3 minutes after our last reply, if the customer hasn't
answered, email them a reminder". Additive: nothing existing changes shape.

- Rules: new event `time_passed`, which needs `timer`:
  `{"since": "our_reply" | "customer_message" | "created", "minutes": 1..525600,
  "unit": "minutes" | "hours" | "days"}` (`minutes` is the length; `unit` is only how it
  is shown, and `minutes` must be whole units). Other events refuse a timer.
  `PATCH /rules/{id}`: leave `timer` out to keep it; moving a rule to another event drops it.
- `our_reply`: our last public reply (an agent's or the AI's), while the customer hasn't
  answered it. `customer_message`: the customer's first message we haven't answered.
  Notes, system lines and automatic replies (from rules, workflows, auto-close) move
  neither, so a reminder doesn't restart its own timer. `created`: the ticket's creation.
- New read-only `active_since` on rules: a time-passed rule only counts moments on or after
  it. It is set when the rule is switched on, and again when its event or timer changes
  while on. Nothing is backfilled.
- The worker checks once a minute. A rule runs once per ticket and moment, on or after its
  time, as long as its conditions match then; resolved, merged and imported tickets are
  left out. The per-ticket cap and the hourly and daily limits hold a run for now (logged
  once as `blocked`, tried again later); loop protection gives the moment up.
- New conditions: `last_reply_by` (`{"by": ["human", "ai"]}`, any event) and `rule_ran`
  (`{"rule_id", "negate"}`, time-passed rules only: that rule ran for this same moment; it
  must name another time-passed rule counting from the same kind of moment).
- Run log (`GET /automation/runs`): new `anchor_at` (the moment a time-passed run counted
  from) and `emails` (the replies a rule run queued: status, attempts, error, sent and
  bounce details). A failed email is retried on its own row; the rule never reruns for it.
- Rule test mode (`POST /rules/test`, `/rules/{id}/test`): new `timer` for time-passed
  rules: `state` (ineligible, no_moment, before_active, not_due, ran, due), `reason` in
  plain words, `anchor_at`, `due_at`.
- `time_passed` is not a workflow trigger.

## 2026-12-10: A customer's chat files reach the ticket

Files a customer sends in a Cevanos chat are copied onto the ticket: the chat's history at
handover, and each new message after it. They show in the message's `attachments`, like an
email's files. A message with only files is no longer dropped: its body says what was sent
("Sent a file: invoice.pdf"). Files Cevanos doesn't send (too large, gone, or Cevanos down)
are named in a system line. No route changes.

The Cevanos side this needs: a customer message in `GET /v1/conversations/{id}/messages`
may carry `files: [{id, name, mime, size}]`, and
`GET /v1/conversations/{id}/messages/{message_id}/files/{file_id}` returns one file's bytes.

## 2026-12-07: Company replaces a contact's organisation text

Migration 0124 moves `hd_contact.organization` into companies, then drops the column: a
contact with no company joins the company of that name (case and runs of spaces ignored),
made when missing, even past the company limit. Erased contacts are left out. Going down
fills the text back from the company.

- `organization` stays on v1 as a deprecated alias of the company's name, removed in v2:
  on contact rows, the contact detail and the ticket's `contact`, it is the company's name;
  on contact creation and `PATCH /contacts/{id}/profile`, it moves the contact to the company
  of that name, made when new (null or blank: no company; 409 when the company limit is
  reached). It can't be sent with `company_id`.
- `POST /companies/from-organizations` is gone: 0124 does that once for everyone.
- The CSV column is `company` (an `organization` or `organisation` header still maps to it). A
  company that doesn't exist yet is created. New `companies_skipped`: rows imported without
  their company because the limit is reached; a dry run counts them too. They are not errors.
  `organization_ignored` is deprecated and always 0.
- A company name matches one saved with other spaces or case: no duplicate is made, and
  creating or renaming to such a name is a 409.
- `POST /tickets` takes `contact.company_id` (unknown company 404). It is linked only when the
  contact has no company.
- Agents (`change_fields`) may now create companies and add or remove members. Renaming and
  deleting a company stay with Admins.
- Importers link a contact without a company to the source's organisation, creating the
  company. Past the company limit the run report counts `company_over_limit`.
- The AI agent contract and the ticket context card still send `customer.organization`, now the
  company's name.

## 2026-12-04: Replay scope for a rule described in words

Additive. No migration.

- `POST /rules/from-text` takes `include_resolved` (default `false`), like the other rule and
  Sandbox replay routes already do. The replay it starts keeps the choice: `GET /replays/{id}`
  answers `include_resolved` as sent. Before this, the field was ignored and that replay always
  skipped resolved tickets.

## 2026-12-04: Companies

Additive. Migration 0123 (`hd_company`, `hd_contact.company_id`).

- `GET /companies` (search `q`, paged by `cursor`/`limit`), `POST /companies` `{name}` (201),
  `PATCH /companies/{id}` `{name}`, `DELETE /companies/{id}` (204; members are unlinked and
  keep their organisation text). Names are 1-200 characters, unique ignoring case (409).
- `GET /companies/{id}`: the company with `member_count` and `open_tickets` / `total_tickets`,
  counted only over the tickets the caller may see (a team-only role sees its own team's).
- `GET /companies/{id}/members`, `POST /companies/{id}/members` `{contact_ids}` (up to 100,
  answers `{linked}`; erased contacts 409, unknown ids 404), `DELETE
  /companies/{id}/members/{contact_id}` (204).
- `GET /companies/{id}/tickets`: the company's tickets with the same paging as a contact's
  ticket list, held to the caller's team scope.
- `POST /companies/from-organizations` (Admin): turns contacts' organisation text into companies
  in batches of 5,000; answers `{created, linked, remaining, skipped_over_cap}`; call again until
  `remaining` is 0. Safe to repeat. At most 10,000 companies per workspace; when that limit is
  reached, contacts whose organisation has no company yet are counted once in `skipped_over_cap`
  and then left out of later answers.
- `GET /tickets` takes `company_id`; a ticket shows `company` (`id`, `name`, `member_count`,
  `open_tickets`, `total_tickets`, counts held to the caller's team); a contact shows
  `company_id` and `company`; `PATCH /contacts/{id}/profile` takes `company_id` (a company id to
  link, `null` to unlink).
- `organization` stays as the company's name, kept in step: linking copies it, a rename updates
  every member. Writing `organization` on a contact that has a company is refused (409), and
  `organization` and `company_id` can't be sent together (422). CSV import and importers leave
  a linked contact's organisation alone (the CSV result counts them).
- A contact merge keeps the survivor's company (or takes the duplicate's); erasing a contact
  clears its company; the privacy export names it.
- Rights: reading needs the ticket-read right; creating, renaming, deleting and linking need
  `manage_contacts` (Admin or a role with the settings right); the backfill is Admin.
- Not included: matching by email domain, company-wide portal access, company fields, a
  company filter in segments, rules or reports, a company placeholder, and a company column in
  the contact CSV.

## 2026-12-04: Bring Zendesk rules over as sandbox drafts

Additive. No migration.

- Admins can call `POST /imports/connections/{connection_id}/rules` on a Zendesk connection.
  `preview` defaults to `true` and writes nothing.
- With `preview=false`, convertible Zendesk triggers are saved as disabled Sandbox drafts;
  live rules are never changed by the import action.
- Creation and public-requester-reply triggers convert when all their conditions and actions
  have safe CeDesk equivalents. Refused triggers include the reasons in the report.
- Zendesk automations and SLA policies are report-only, with guidance for rebuilding them in
  CeDesk.
- Other sources answer 422 because they cannot bring rules over.
- Not included: automations or SLA policies as drafts, Freshdesk or other sources, and Replay
  for rules whose event is not `created`.

## 2026-12-03: Email providers: Postmark, and hardening

- `kind` now also takes `postmark` (its SMTP with the Server API token; our Message-ID kept
  with `X-PM-KeepID`; `config.message_stream`, default `outbound`). `inbound_secret` is a
  webhook password (16+ characters) that Postmark sends with each post (Basic auth, in
  the URL). `/mime` takes its inbound webhook (JSON with `RawEmail`), `/events` its
  Delivery, Bounce and SpamComplaint webhooks. A wrong password answers 401 (Postmark keeps
  retrying), never 403 (it would give up).
- `/mime`: an email posted without its raw content (a setup step missed) is answered 200
  with outcome `not_raw`, noted in the audit log (`provider_email_not_raw`), and sets the
  provider's status to `error` with code `inbound_not_raw`. Before, 422 (and retries).
- Webhooks (`/sns`, `/mime`, `/events`): a made-up provider id answers 404 before the body
  is read. Too many refused posts (30 in 10 minutes) from one address for one provider, or
  for unknown ids, answer 429 with Retry-After; signed posts never count.
- `GET /email/failed`: new fields `via`, `provider_id`, `error_code`.
- New `POST /email/failed/retry` (Admins): `{provider_id, reroute}` puts that provider's
  failed emails back in the queue, 500 at a time (`more` says if any are left). With
  `reroute`, each goes through the provider its From address uses now. Audited
  (`email_provider_failed_retried`).
- A provider that answers "too many" (`rate_limited`) or "daily quota used up" (SES
  `quota_exceeded`) is not tried again until its Retry-After (default 1 minute, at most 1
  hour); its other emails wait, not fail.
- A send refused for its From address (`sender_not_verified`) no longer sets the
  provider's status to `error` (the test still reports it): it is about that address.
- Delivery events are kept 90 days.
- A provider's id too long for the table is cut to fit when stored, so storing it never
  fails after the email went (which would send it twice).

## 2026-12-03: Email providers: Zoho Mail, SendGrid and Mailgun

- `kind` now also takes `zoho` (Zoho Mail: SMTP, and IMAP with the same password),
  `sendgrid` (its SMTP relay; API key with Mail Send) and `mailgun` (its API with the raw
  email, US or EU). The catalog lists them, with `data_centres` for Zoho.
- `ProviderOut.events_url` (new) and `webhook_url` give the addresses to set in SendGrid
  or Mailgun.
- New, called by the provider (no sign-in, signature checked first):
  `POST /inbound/providers/{id}/mime` (SendGrid Inbound Parse in raw mode, signed by its
  security policy; or a Mailgun Route, signed with the webhook signing key) and
  `POST /inbound/providers/{id}/events` (SendGrid's signed Event Webhook; Mailgun webhooks).
  403: not signed with the provider's key. 404: no such provider, or not set up for it.
  Email lands in the provider's own workspace only; each event is recorded once, and a
  hard bounce reaches the reply's ticket.
- New error code `imap_disabled` (the mailbox doesn't allow IMAP). A sender the server
  refuses (SMTP 550/553, e.g. Zoho's "Relaying disallowed") is `sender_not_verified`; an
  email over the provider's size limit fails at once with `too_large`.
- Zoho's test lists `capabilities.aliases_needed`: support addresses that must be aliases
  of the mailbox.
- A reply the provider dropped or rejected (SendGrid `dropped`, Mailgun or SES `rejected`)
  is handled like a hard bounce: the reply is marked and its ticket is told.
- A provider that is turned off still receives email and events (`/sns`, `/mime`,
  `/events`): off stops sending only. Before, `/sns` answered 404 and SNS gave up.
- An email over the server's size limit is answered 200 with outcome `too_large` (so the
  provider doesn't retry it) and recorded in the audit log (`provider_email_too_large`).

## 2026-12-03: Email providers (Amazon SES, any SMTP/IMAP server)

Additive, and off unless the server sets `CEDESK_EMAIL_PROVIDERS_ENABLED` (every route below
answers 404 until then). Migrations 0125 (`hd_email_provider`, `email_provider_directory`,
`hd_email_address.provider_id`, `hd_email_out.via = 'provider'` with `provider_id`,
`provider_message_id`, `delivered_message_ids`, `error_code`) and 0126 (`hd_email_event`).

- `GET /email-providers/catalog`: the kinds offered (`ses`, `smtp`), their ways in, SES regions.
- `GET|POST /email-providers`, `GET|PATCH|DELETE /email-providers/{provider_id}` (Admin). Secrets
  (`secret`, `inbound_secret`) are write-only: only `secret_hint` (last 4) comes back. A change
  to how it connects makes `status` `unverified`. DELETE: 409 while addresses chose it or emails
  wait for it. Turning off, un-defaulting or deleting the default provider while addresses send
  through it needs `move_to_server` (else 409). Audited (`provider_added`, `provider_changed`,
  `provider_deleted`).
- `POST /email-providers/{provider_id}/test` (Admin): signs in (SMTP, IMAP) or reads the SES
  account (sandbox, quota, paused) and each sender domain's verification and DKIM. Sends nothing.
  `{ok, code, message, provider}`; 409 within 10 seconds of the last test.
- `PUT /email-addresses/{address_id}/provider` `{provider_id | null}` (Admin): the address's own
  provider; null: the workspace default. 409 for a Microsoft 365 address.
- `EmailAddressOut` gains `provider_id`, `effective_provider_id` and `sends_through`
  (`server`, `provider`, `microsoft`).
- `POST /inbound/providers/{provider_id}/sns` (no sign-in; Amazon SNS signs it): SES email in
  (receipt rule: S3 + SNS) and SES delivery events (configuration set). 403 unless signed by SNS
  for a topic set on the provider. Email that comes in this way can only land in the provider's
  workspace.
- An email queued for a provider is sent through it only; when it can't be, it waits and then
  fails with a plain-words `last_error` (never another sender). With providers off on the
  server it fails at once (send it again from Failed emails later). Campaigns can't use an
  address that sends through a provider yet: refused at start, and a sending campaign whose
  address takes a provider is paused (and can't be resumed until it is moved).

## 2026-12-03: Share a portal ticket with colleagues

Additive. Migration 0121 (`hd_ticket_share`).

- Customer (portal token): `POST /portal/tickets/{ticket_id}/shares` `{email, role}` (`role`
  `view` or `reply`, default `view`), `GET /portal/tickets/{ticket_id}/shares`,
  `DELETE /portal/tickets/{ticket_id}/shares/{share_id}` (204).
  - Only the person who opened the ticket can share it (a colleague gets 403). The address must
    be one the portal allows (422) and not their own. At most 20 people per ticket and, per
    customer, 20 new shares an hour (429). 409 for a demo ticket, a merged ticket or an erased
    customer. Inviting an address again changes the role.
  - The colleague gets one email a day per ticket that says a ticket was shared with their
    address and links to it. It carries nothing the customer typed. They sign in with the usual
    emailed code. Nothing is granted by email domain or by being copied on an email, and there
    are no public links.
  - The customer who opened the ticket sees everyone it is shared with; a colleague sees only
    their own row and can remove themself. Removal takes effect on the next request. Emails
    already delivered can't be recalled.
- The portal's ticket list, ticket and file routes now include tickets shared with the signed-in
  customer. Rows and tickets gain `shared`, `can_reply` (false: view only; replying answers
  403) and `shared_by` (first name of the person who opened it). A colleague never sees the
  rating, and can't rate.
- Agents: `GET /tickets/{ticket_id}/shares`, `DELETE /tickets/{ticket_id}/shares/{share_id}`
  (204; whoever may edit the ticket). A ticket shared with people can't be merged into another
  until they are removed (409).
- Erasing a customer revokes the grants they hold and the grants on their tickets. Merging two
  customers moves the grants to the survivor (the higher role stays). Audited as
  `ticket_shared`, `ticket_share_changed`, `ticket_share_revoked`, by ids and role only.
- Not included: company-wide access, notification emails to colleagues, live updates for
  colleagues.

## 2026-12-03: Several business-hours calendars

Additive. Migration 0120 (`hd_calendar`; `calendar_id` on `hd_holiday` and `hd_sla_policy`).

- The workspace's calendar stays the default. Admins can add up to 10 extra named calendars
  (time zone, days, hours or 24/7, their own holidays) and let an SLA policy use one:
  `POST /sla/calendars`, `PUT /sla/calendars/{calendar_id}`,
  `DELETE /sla/calendars/{calendar_id}` (409 while a policy uses it), `calendar_id` on
  `PUT /sla/policies` policies and on `POST /holidays` (null: the default calendar).
  `GET /sla` lists them as `calendars`, with the policies that use each.
- A ticket's clock runs on the calendar of the policy it matches (first match wins, as for
  targets); a policy with no calendar uses the default. Changing a ticket's priority or VIP
  flag can therefore change its calendar and deadline, as it already could change its targets.
- Preview: `PUT /sla/policies`, `PUT /sla/calendar`, `PUT /sla/calendars/{id}` and
  `POST`/`PATCH /holidays` take `?preview=true` (the POST answers 200, not 201): nothing is saved, and the response carries
  `affected_open_tickets`, the number of open tickets whose deadline would move. Removing a
  holiday has no preview. Results already recorded for resolved tickets don't change.
- "Why this SLA?" names the calendar a clock ran on (`calendar.name`, null for the default).
  Reports keep using the default calendar's time zone.

## 2026-12-02: Split a ticket

Additive. Migration 0119 (`hd_split`: the record of each split).

- `POST /tickets/{ticket_id}/split` `{message_ids, subject?, assignee_id?}` (reply,
  change-fields and create-ticket rights; `Idempotency-Key` honoured) moves the chosen messages
  to a new ticket; 201 `{ticket_id, label, moved}`.
  - The messages move, they are not copied: they keep their ids, times and files, so a customer
    replying to a moved email lands on the new ticket. Customer messages, replies and notes can
    move (not system lines). At least one is from the customer, and the ticket keeps at least
    one customer message. A message a merge copied can't move.
  - The new ticket has the same customer, channel, priority, type, team, fields and tags. Its
    SLA clock starts at the earliest moved message, so it counts as created then. It goes to the
    source's assignee when the caller may give it to them, else it is routed. Its "ticket
    created" rules do not run, routing and the SLA do, and it does not count toward the plan's
    tickets a month.
  - The two tickets are linked and each gets a line; the customer is not told. Audited as
    `split`. 409 for a live chat, a demo ticket, a merged ticket or an erased customer.

## 2026-12-02: Export a case file

Additive. No migration.

- `POST /tickets/{ticket_id}/case-file` `{mode, include_files}` answers a ZIP: `case.html`
  (printable), `case.json`, `manifest.json` and `files/`.
  - `mode` `shareable` (default): public messages and their files only, no internal notes,
    system lines, tags or fields (needs the transcript right). `internal`: everything,
    including notes, tasks, time, approvals, links, SLA, rating and side conversations (needs
    the right to assign others).
  - `manifest.json` lists every message and file, and every file left out with the reason
    (infected, erased, still being scanned, size or file-count limit), so an incomplete export
    never looks complete.
  - Limits: 5,000 messages, 20 MB of message text (413 beyond); at most 100 files and 50 MB of
    files (the rest are left out and listed). Hourly limits per member (10) and per workspace
    (100) answer 429. 409 for an erased customer or a demo ticket. Audited as
    `case_file_exported` (counts only).

## 2026-12-02: Planned leave with ticket cover

Additive. Migration 0118 (`hd_agent_leave`: a planned absence; `hd_agent_leave_move`: every
ticket a leave moved).

- `GET /agents/{member_id}/leave-preview?from_date&to_date&scope` (your own leave, or anyone's
  with the right to assign tickets to others): what the leave would hand over, before it is
  confirmed. Counts of the agent's unresolved tickets (`open_count`, `pending_count`, `total`),
  `overdue`, `due_in_window` (SLA due from now until the leave ends: due, not breached),
  `needs_attention`, `to_move` for the scope used, the first `tickets` it would hand over, and
  `candidates` (each possible cover agent with `open`, `capacity` and `after`, the load they
  would carry if they took everything). `free_slots` estimates what the available agents could
  still take. It is an estimate: which tickets move is worked out again when the leave starts.
- `POST /agents/{member_id}/leave` `{from_date, to_date, cover_mode, cover_member_id?, scope?}`
  plans it; 201. Dates are whole days in the business-hours time zone (else the workspace's,
  else UTC), the last day included. A leave can start today, not in the past, lasts at most 365
  days and cannot overlap another of the same person (409). Not available to API keys.
  - `cover_mode`: `agent` (the tickets go to `cover_member_id`), `team` (each is routed across
    the agent's team by skill and capacity, like a new ticket), `none` (only the status changes).
  - `scope`: `due` (tickets that need attention before the leave ends: SLA due or overdue, or a
    snooze ending inside it) or `all` (every unresolved ticket). Default: `due` for a leave of
    up to 3 days, `all` for a longer one. It is the planner's choice; the people receiving
    tickets have none.
- `GET /agents/{member_id}/leave` lists a member's leaves that are planned or going on.
  `DELETE /agents/{member_id}/leave/{leave_id}` cancels one that has not started, or ends one
  that has, now (the status comes back, tickets already handed over stay). 409 when it is over.
- At the start, the worker sets the agent Offline (their earlier status is kept) and hands
  tickets over, most urgent first, in batches of 50 a minute; each ticket gets the line
  "Assigned to X by Y (leave cover)". Each receiver gets one bell with the count, and whoever
  planned the leave hears of tickets nobody could take (they stay unassigned). At the end the
  status comes back if it is still Offline. Tickets are not given back.
- While a leave is going on, `PUT /me/status` answers 409, and so does an Admin's
  `PATCH /agents/{id}/routing` when it sets `status` (other routing fields still work).
- A ticket the hand-over could not move (one the database refuses, say) is not tried again and
  counts in `failed_count`; it stays with the agent and whoever planned the leave is told. A
  ticket someone else reassigned meanwhile is never overwritten. Leaves and their move records
  are deleted a year after they ended.
- Starting the leave also stops the agent's running timer: its time is logged as an entry
  ("Timer stopped when the leave started"); a timer forgotten for more than 12 hours is
  dropped without one.
- A customer's reply on any ticket whose owner is on leave routes it in its team (skills and
  capacity) and tells the new owner; with no team it is left unassigned.
- `LeaveOut` has `moved_count`, `unassigned_count` and `failed_count`. A customer reply
  routed away from the owner counts as a move too.
- `GET /agents` rows gain `leave` (the next or current leave: `id`, `starts_at`, `ends_at`,
  `status`, `cover_mode`, `cover_name`) or null.
- `GET /tickets/{ticket_id}/sla-explanation`: each clock gains `handover` when a leave handed the
  ticket over while it ran: `from_name`, `to_name`, `at`, `minutes_left` (business minutes to
  the deadline then) and `inherited_late` (less than a quarter of the target was left;
  information only). The breach is still counted against the owner at the deadline.

## 2026-12-02: Scheduled replies

Additive. Migration 0117 (new `hd_scheduled_reply` table with workspace RLS; notification
kind `scheduled_reply`).

- `POST /tickets/{ticket_id}/messages/scheduled` schedules a reply; `GET` on the same
  path lists scheduled and returned replies. `PATCH` and `DELETE` on
  `/tickets/{ticket_id}/messages/scheduled/{scheduled_id}` edit/reschedule or cancel one,
  and `POST .../{scheduled_id}/send-now` sends it immediately. Scheduled replies create no
  customer-visible message until they are sent.
- A reply can be held when the customer replied after it was scheduled, if
  `hold_if_replied` is true. A ticket resolved after scheduling also holds the reply;
  scheduling while it is already resolved still sends it. Held replies return to the
  author to edit and reschedule.
- Due replies are normally sent within about a minute of `send_at`. The author is notified
  with kind `scheduled_reply` when a reply is held because the ticket was resolved or
  cannot be sent; a customer-reply hold uses the existing `customer_reply` notification.
- Editing, cancelling or sending a reply whose status changed returns 409. Scheduling or
  editing on a merged ticket also returns 409.

## 2026-12-02: A timer on the time log

Additive. Migration 0116 (`hd_time_timer`: the one timer a member has running).

- `POST /tickets/{ticket_id}/time/timer` (reply right, edit access to the ticket) starts
  your timer; 201 `{running, stopped}`. You have one timer: starting on another ticket
  stops the one running and logs its time (the entry comes back as `stopped`). Starting on
  the ticket that already runs changes nothing.
- `POST /tickets/{ticket_id}/time/timer/stop` `{minutes?, note?, billable?}` stops it and
  logs the elapsed time, rounded up to whole minutes (at least 1); 201 time entry.
  `minutes` replaces the clock. 409 when no timer runs on this ticket.
- 409 `TimerStale`: a timer that has run more than 12 hours is never logged by itself. On
  stop without `minutes`, and on a start that would replace it, the answer carries
  `details: [{ticket_id, elapsed_minutes}]`; `elapsed_minutes` is capped at 1440 so it can
  be sent back as `minutes`.
- `GET /me/timer` returns your running timer on any ticket (`ticket_id`, `ticket_label`,
  `ticket_subject`, `started_at`, `elapsed_seconds`, `stale`) or null.
- `PATCH /time/{entry_id}` `{minutes?, note?, billable?}` changes a time entry: your own, or
  any as an Admin. Like logging and removing time, it is not audited.
- `GET /tickets/{ticket_id}/time` gains `running` (your own timer, when it runs on this
  ticket). Every time entry gains `ticket_id`.
- No timer on a merged ticket (409). Stopping your own timer needs no access to the ticket, so
  it can never get stuck when the ticket moved to a team you cannot edit.
- The timer routes are for people: Light Agents and API keys get 403 (`GET /me/timer`
  returns null for them, and `running` is null for a key).

## 2026-12-02: Bounced replies come back to the ticket

Additive. Migration 0115 (`hd_email_out`: status `bounced` and the bounce's details;
notification kind `reply_bounced`).

- A hard bounce (5.x.x) of a ticket reply used to be dropped as an automatic email. It is
  now matched by the reply's Message-ID AND the bounced address being one the reply went
  to (To or CC); anything else is ignored as before. Soft bounces and delays are left
  alone.
- The reply is marked `bounced` (once: a second copy of the bounce changes nothing) and
  the ticket gets the line "Reply to {address} bounced: {status} {reason}". When the
  customer's own address (To) bounced, a pending or resolved ticket opens again (a resolved
  one counts as a reopen) and the assignee is told (`reply_bounced`). A merged ticket's
  bounce goes to the ticket it was merged into.
- Messages: `delivery` may be `bounced`; new `delivery_reason` (the mail server's reason).
- `POST /tickets/{ticket_id}/messages/{message_id}/resend` (reply right, edit access to the
  ticket) `{to?}`: sends a bounced or failed reply again, a copy with a new Message-ID;
  202 `{to: [addresses]}`, who it goes to.
  - Bounced: only to the address that bounced, or `to` in its place. The others on the
    reply (To or CC) already have it.
  - Failed (never sent): to everyone it was for, with `to` in place of the first To
    address.
  - The reply's stored headers name the new copy only when nobody got the original, so the
    customer's answer to the original still threads back.
  - 409 when it didn't bounce or fail, or a copy is already waiting to go out. The
    customer's saved email isn't changed. Audited as `reply_resent` (counts only).
- Bounces arrive only where the support address forwards to CeDesk (like customer replies).

## 2026-12-02: Import record checks and sign-off

Additive. Migration 0114 (new table `hd_import_check`, workspace RLS; `hd_import_run`
sign-off columns; import event kind `signed_off`).

- Each imported ticket is checked when it is written against what the source gave, as
  CeDesk maps it: messages and files (fewer is a problem), tags, status, priority, field
  keys, rating. What the source gave is kept in `hd_import_seen`; only tickets with a
  problem get a row. A sync re-import checks the ticket again.
- `GET /imports/runs/{id}/checks?state=open|accepted&cursor&limit` (settings right):
  `{checks: [{id, ticket_id, ticket_number, ticket_subject, external_id, state,
  checked_at, problems: [{kind, expected, saved, changed_since_import, note}]}],
  next_cursor}`.
- `POST /imports/runs/{id}/checks/recheck`: reads again what CeDesk holds now;
  `{run_id, checked, with_problems, open, changed_since_import}`. A difference that wasn't
  there at import is labelled "changed in CeDesk since import" and is not an open
  exception.
- `POST /imports/runs/{id}/sign-off {note?, accept_exceptions?}`: once, on a finished run.
  409 while record checks or failures are open, unless `accept_exceptions` with a note (the
  open checks are then accepted and counted; checks only changed in CeDesk since import are
  neither counted nor accepted). Event and audit `signed_off` (the audit keeps whether there
  was a note, not its text).
- The run gains `open_checks`, `signed_off_at`, `signed_off_by_id`, `signed_off_by`,
  `sign_off_note`, `accepted_exceptions`; history items the sign-off fields.
  The go-live checklist has an 8th check, `signed_off`. Checks can now also be `warning`
  (shown, doesn't block go-live): `signed_off` is a warning when a sync after the sign-off
  found new mismatches. "We're live" (sync-stop) doesn't require the sign-off.

## 2026-12-01: "Why this SLA?" on a ticket

Additive. Migration 0113 (new table `hd_sla_outcome`, workspace RLS).

- SLA results are now recorded when they happen, one per ticket and clock, so a later
  change to policies, targets or business hours doesn't rewrite them:
  - the breach worker records `breached` with the owner at the deadline, before the
    `sla_breached` rules run;
  - a sweep each minute records clocks that stopped in the last 6 hours (`met`,
    `breached`, `no_reply`) with the qualifying reply and the owner at the stop. An older
    stop is never recorded later, even when the ticket is changed: it stays `live`. A clock breached earlier stays breached and
    keeps its owner at the deadline. After a reopen, the next resolve replaces the record.
  - Merged and imported tickets are never recorded.
- `GET /tickets/{ticket_id}/sla-explanation` (the `reports` right: Supervisors and Admins,
  and custom roles given it; plus the same scope check as opening the ticket):
  `{first_reply, resolve}`, each `{state, source, policy, target_minutes, started_at,
  due_at, stopped_at, used_minutes, paused_minutes, calendar: {timezone, days, opens,
  closes, always_open, holidays: [{day, name}]}, owner: {assignee_id, assignee_name,
  team_id, team_name} | null, reply: {kind, author, at} | null, recorded_at}`.
  `source` is `recorded`, or `live` (worked out now with today's settings) for a running
  clock or one with no record (stopped before this release). 403 without the reports
  right; 404 for a ticket the caller can't open.
- The ticket's SLA pill and the reports are still worked out live (unchanged).

## 2026-12-01: Undo a bulk edit

Additive. Migration 0112 (new tables `hd_bulk_batch`, `hd_bulk_item`, workspace RLS).

- `POST /tickets/bulk` answers also carry `batch_id` and `undo_until` (24 hours later).
  Both are null when no ticket changed (nothing to undo).
- `POST /tickets/bulk/{batch_id}/undo` (`bulk_edit`, and the edit's author or the
  settings right) puts each ticket back to what it had before, through the same path as
  `PATCH /tickets/{id}` with the caller's rights: history lines, rules, SLA and events as
  for a manual edit. Answer `{results: [{ticket_id, ok, outcome, reason}], restored,
  skipped, failed}`:
  - `skipped`: someone changed that ticket since (never overwritten), or a snooze time has
    passed;
  - `failed`: refused by a check, e.g. team scope or a required resolution receipt.
  - A team change undoes the assignee routing chose too; tag undo touches only the tags
    that edit really added or removed; a snooze undo keeps a waiting ticket waiting.
- Not undone: emails, surveys, notifications, webhooks and rules that already ran.
- 404 unknown; 403 not the author and no settings right; 409 undone already, being undone
  right now, or older than 24 hours (an undo that stopped part-way can be run again after
  10 minutes; it skips the tickets already put back); counts as one bulk request (429). Audited as `bulk_undone`.
- Kept 7 days, then pruned by the worker.

## 2026-11-30: Rule checks: why a rule ran or didn't on a ticket

Additive. Migration 0111 (new table `hd_rule_check`, workspace RLS). Rule behaviour is
unchanged.

- Each time the live rules run for an event on a ticket and at least one rule is enabled
  for it, every enabled rule's outcome is kept: `ran`, `no_change` (it matched; nothing
  to change), `blocked` (a safeguard stopped it; with the reason) or `no_match` (with
  each failed condition and what the ticket had, as test mode says it, never message
  text). A record is kept even when no rule ran. Workflows stay in the run log.
- `GET /tickets/{ticket_id}/rule-checks` (Admin, the settings right): the last 20 events,
  newest first, `[{id, event, checked_at, entries: [{rule_id, name, current_name, order,
  outcome, reason, failed: [{condition, why}]}]}]`. `name` is the rule's name when it was
  checked; `current_name` its name now (null once deleted). 404 when the ticket doesn't
  exist.
- Kept 30 days, pruned by the run-log sweep.

## 2026-11-30: Replay the Sandbox against the live rules

Additive. Migration 0110 (`hd_rule_replay`: kind `sandbox`, new `team_counts` column).

- `POST /sandbox/replay` (Admin, the settings right) `{ticket_limit?}` (1-1000, default
  500) returns 202 with a replay, as `GET /replays/{id}`. It runs every enabled live rule
  and every enabled Sandbox rule for `created` on the newest tickets, both from the ticket
  as it is now, and reports where they would end differently. Both rule sets are copied
  at start, so editing, deploying or deleting the Sandbox later doesn't change the result.
  Read-only, like every replay. Workflows are not included. 404 without a Sandbox; 409
  while another replay is queued or running. Cancel with `POST /replays/{id}/cancel`.
- The replay object: `kind` may be `sandbox`; new `team_counts`
  (`{"live": {team: n}, "draft": {team: n}}`, with "No team" and "Deleted team"; `{}` for
  other replays) and `event` (`created` for a sandbox replay, else null). For a sandbox
  replay, `would_change` counts tickets that end differently (a field, a tag, or what the
  rules would do: an email, a webhook, a follower, a snooze); each sample's `changes` is
  `{field, before: live value, after: Sandbox value}` (tags: `before` only the live rules
  add, `after` only the Sandbox rules add); `said` lines start with `Live: ` or `Draft: `;
  `conflicts` and `would_wait` are always 0.
- Rolling deploy: an older worker that picks up a sandbox replay marks it failed; start it
  again once every API and worker runs this version.

## 2026-11-30: First-reply SLA: resolved without a reply is not "met"

Fix. No migration.

- A ticket resolved **within** its first-reply target without any agent reply used to show
  its first-reply clock as `met` and counted as met in reports. Its first-reply clock is now
  `no_reply` (ticket `sla.first_reply.state`), and the team report leaves it out of
  `first_reply_sla_met_percent` / `first_reply_sla_measured`.
- Resolved **after** the target without a reply stays `breached`, as before.
- New summary field `first_reply_sla_no_reply`: how many tickets were left out for this
  reason. Also in the CSV.
- `sla.state` (the pill's current clock) never shows `no_reply`: once the first-reply clock
  stops, the pill shows the resolve clock.
- Rules and workflows can't test for `no_reply` (`sla_in` refuses it; the catalog doesn't
  list it): rules only run on open tickets.
- **Effect on existing workspaces:** the first-reply SLA met % can drop for past periods,
  because tickets closed without a reply no longer count as met.

## 2026-11-30: Add a customer without a ticket

Additive. No migration.

- `POST /contacts` (Agents and up: the right to change ticket fields; audited, ids only):
  `{email, name?, phone?, organization?, vip?, attributes?, note?}` returns 201 with the
  customer, as `GET /contacts/{id}`. The email is trimmed and lower-cased. Without `name`,
  the part of the address before the @ is used. `attributes` are checked as in
  `PUT /contacts/{id}/attributes`; `note` becomes a private note. Nothing is sent to the
  customer.
- An address already in use (also one merged into another customer) is 409 `Conflict` with
  `details: [{"field": "email", "message": "...", "contact_id": "..."}]`, so the app can open that customer.
- Error bodies may now carry `details` on a few non-validation errors that name a record.

## 2026-11-30: Handover insights

Additive. Migration 0109. AI-native plan PR 13 (Feature W1). `GET /me` `ai_features` gains
`handover_insights` (needs `manage_ai`). Needs Cevanos `POST /v1/handovers/insights` and
`POST /v1/suggestions`. CeDesk never changes Cevanos: it sends a suggestion, a Cevanos
Admin decides there.

- Once a week (after the week ends in the workspace's time zone), last week's resolved
  Cevanos tickets are grouped by handover reason and topic. Cevanos gets the counts and at
  most 5 examples per group (subjects with names, emails, phones and card numbers removed).
- `GET /ai/handover-insights?week=2026-11-23` (a Monday; default the newest week): groups,
  most handed over first, with example tickets and Cevanos's suggestion. Locked without
  Cevanos.
- `POST /ai/handover-insights/{id}/send`: the suggestion to Cevanos; sending again gives
  back the same `cevanos_suggestion_id` (Idempotency-Key = the insight's id). 409 when
  dismissed or when there is no suggestion.
- `POST /ai/handover-insights/{id}/dismiss` → 204 (409 once sent).

## 2026-11-30: Learning from edits

Additive. Migration 0108. AI-native plan PR 12 (Feature 12). `GET /me` `ai_features` gains
`learning` (needs `manage_ai`). Uses `examples[]` in Cevanos `POST /v1/drafts`.

- `GET`/`PUT /ai/settings` gain `learning_enabled`, off by default. Turning it on needs
  Cevanos (409 `cevanos_not_connected`); off always works. Audited.
- While on, an AI draft an agent edited before sending is kept (the draft and what was
  sent, card numbers removed), with the ticket's topic and language. Sent as-is: nothing
  kept. Kept 180 days; deleted with the ticket or when the customer is erased (`counts`
  `learning_examples`).
- A draft request carries at most 12 of this workspace's examples with the same topic and
  language, the newest first; the draft's `examples_used` says how many.
- `GET /ai/learning/examples` (cursor list) and `DELETE /ai/learning/examples/{id}`
  (audited), for `manage_ai`.

## 2026-11-30: Help-center gaps

Additive. Migration 0107. AI-native plan PR 15 (Feature 9). `GET /me` `ai_features` gains
`help_gaps` (needs `settings`). Needs Cevanos `POST /v1/knowledge/gaps` and
`POST /v1/articles/draft`. The AI never publishes.

- Without Cevanos: a public help-center search that finds nothing is kept (words, language,
  the hashed `visitor` id; never an IP) for 90 days. `GET /public/{workspace}/articles`
  gains optional `visitor`. `GET /help-center/search-misses?from&to`: most asked first.
- Votes gain an optional `reason` (at most 300 characters, only with `"helpful": false`;
  422 otherwise). `GET /articles/{id}/vote-reasons`.
- Once a day with Cevanos: the last 30 days' ticket subjects (redacted), the search misses
  and the article titles go to Cevanos; gaps need at least 3 examples and must not repeat
  an article. `GET /help-center/gaps?state`, `POST /help-center/gaps/{id}/draft-article`
  → 201 (a `draft` article through the normal article service; 409 if already drafted or
  dismissed), `POST /help-center/gaps/{id}/dismiss` → 204.
- Articles with 5 or more "not helpful" votes (and more than "helpful") in 30 days get a
  suggested edit, at most 5 a night: `GET /articles/{id}/ai-edit-suggestion` (404 when
  none). Never applied.

## 2026-11-30: Duplicates and merge across languages

Additive. Migration 0106. AI-native plan PR 16 (Feature 13). `GET /me` `ai_features` gains
`cross_language` (needs `reply`). Needs Cevanos `POST /v1/duplicates/compare`; the existing
`/v1/translate` is reused. The AI only suggests: nothing is merged without a person.

- `GET /tickets/{id}/possible-duplicates` gains `ai_state`, `ai_reason`, `ai_pending`, and
  per suggestion `by_ai`, `confidence`, `languages`. For the customer's open tickets in
  another language (or an unknown one) that the keywords score below 3, at most the 10
  newest, a background check is queued (never a wait on the page). A "same problem" answer
  at 75% or more counts +3, with the reason "same problem (AI, Hindi → English), 88%: …".
  Each pair is asked once for what was sent (stored with a hash); a new customer message
  asks again. "Not a duplicate" hides the AI suggestion and stops the checks. Sent: each
  ticket's subject and customer text (first and newest message), card numbers removed, at
  most 2,000 characters; no names or emails. Without Cevanos: keyword suggestions as
  before, `ai_state: locked`.
- `POST /tickets/{id}/possible-duplicates/ai-check` → 202 (same body as the GET): ask again
  now. Needs `reply`; the AI gate applies (409 `cevanos_not_connected` without Cevanos).
- Merge across languages: the ticket's `language` becomes the language of the customer's
  newest message, with a line ("Customer wrote in Hindi and English; replies in Hindi
  (newest)"), and a job translates the copied customer messages (at most 20) into the
  team's language. Originals are never changed. Unmerge removes the copies and their
  translations.
- Messages (`GET /tickets/{id}/messages`, the ticket) gain `translation` `{language, text,
  from}` when one is stored, the team's language first.
- `POST /messages/{id}/translate` `{"to": "en"}` (default the team's language) → `{language,
  text, from, stored}`. Needs `reply`; the AI gate applies. Stored beside the message; a
  stored one is returned with no new call.
- `PATCH /tickets/{id}` gains `language` (the reply language, set by hand).
- `GET`/`PUT /ai/team-language` `{language}` (default `en`); PUT needs `manage_ai`.
- Erasing a customer deletes their translations and duplicate checks.

## 2026-11-30: Weekly report summary

Additive. Migration 0105. AI-native plan PR 14 (Feature 7). `GET /me` `ai_features` gains
`weekly_summary` (needs `reports`). Needs Cevanos `POST /v1/summaries/report`.

- The worker makes last week's summary (Monday to Sunday, the workspace's time zone) for
  each workspace connected to Cevanos, on the chosen day and hour (default Monday 07:00).
  Only numbers, team names and topics go to Cevanos; never a customer's or an agent's
  name. A text with a number CeDesk didn't work out is not shown; the one suggestion is
  dropped unless it points at a number of the summary. No usable answer: asked again every
  hour for 24 hours. A week with under 5 tickets is "not enough data" (no Cevanos call).
- `GET /reports/ai-summary?week=YYYY-MM-DD` → `{ai_state, reason, period: {from, to},
  state, text, suggestion, numbers, created_at, updated_at}`; default the newest; 404 when
  none. Needs `reports` and a role that sees every team (403). `ai_state` locked or off:
  `text` and `suggestion` are null.
- `POST /reports/ai-summary/regenerate` → 202 `{job_id, state}`; the AI gate applies; 429
  within an hour of the last time.
- `GET`/`PUT /reports/ai-summary/settings` `{day 1-7, hour 0-23}` (+ `timezone`); PUT needs
  `manage_ai`.
- Report schedules gain `include_ai_summary` (PATCH; default false): the summary goes at the
  top of the email when the owner sees every team; missing, the email is sent as before.

## 2026-11-30: Import mapping: tags and fields by hand, and AI suggestions

Additive. Migration 0104. AI-native plan PR 11 (Feature 8). `GET /me` `ai_features` gains
`import_mapping` (needs `settings`). Needs Cevanos `POST /v1/imports/map`.

- Run options (`dry-run`, `run`) gain `tag_map {source tag: CeDesk tag | null}` and
  `field_map {source field: CeDesk field key | null}`: rename a tag or field, or drop it
  (null). Keys are matched as an import cleans them (`"VIP Customer"` is `vip-customer`);
  anything not listed is kept as before. A field can't be mapped onto CeDesk's own
  import fields (`more_tags`, `source_*`). Works without Cevanos.
- `GET /imports/connections/{id}/discover` gains `ai: {state, reason, suggestions}`:
  `state` is AI import mapping for you (`locked` without Cevanos); discover, the keyword
  team guess, dry run and import work in every state.
- `POST /imports/connections/{id}/ai-suggest` (Admin; locked without Cevanos; the AI gate
  applies) → `{made_at, groups: [{source_id, team_id, confidence, reason, check}], tags:
  [{source, cedesk, confidence, reason, check}], fields: [...]}`. Only names and types
  go to Cevanos (the source's groups, and the tags and custom fields on its first page of
  tickets, with a guessed type; CeDesk's teams, most used tags and ticket fields), never
  ticket content. Suggestions for anything CeDesk didn't offer, or pointing at a team,
  tag or field key that can't be used, are left out; `check` marks a confidence under
  0.7. Kept on the connection; never applied: send the mapping you want with the run.

## 2026-11-30: The "ask or tell" box

Additive. Migration 0103. AI-native plan PR 10 (Feature 6). `GET /me` `ai_features` gains
`ask`. Needs Cevanos `POST /v1/ask/classify` (`text`, `schema`, `names` (team and member
ids and names), `today` → `{type, filter, report, change, reason}`) and `POST
/v1/ask/phrase` (`question`, `numbers` → `text`).

- `POST /ask {text (≤ 500)}` → `{id, type, message, filter, list_filter, count,
  tickets[≤ 50], report, phrased_by_ai, change, proposal_id, reversible}`. Locked without
  Cevanos; the AI gate applies; 30 a minute per person (429). Cevanos only turns the
  sentence into an intent and never gets ticket or customer data; CeDesk checks it (ids
  must be ones it offered; anything else is `unclear` or `refused` and nothing runs) and
  runs it with your own rights and team scope:
  - `search`: status, priority, team, assignee (a member, `me`, `none`), tag, VIP,
    waiting, older than N hours. `list_filter` is the same as `GET /tickets` parameters
    when the list has those filters.
  - `question`: a report definition, as `POST /reports/run` takes it (needs `reports`,
    403 otherwise). `message` is Cevanos's sentence from CeDesk's numbers; when it uses a
    number CeDesk didn't work out, or phrasing fails, CeDesk's own sentence is shown
    (`phrased_by_ai: false`).
  - `change`: one of assign, team, priority, add or remove a tag, status pending or
    resolved, on at most 200 tickets (422 above). Needs `bulk_edit` and that change's
    right. Nothing changes until Confirm.
- `POST /ask/{proposal_id}/confirm` → `{done, unchanged, failed: [{ticket_id, code,
  message}], action_ids}`. Never locked (no AI call). Only the person who asked, within
  30 minutes (410), once (409). Each ticket is changed as you through the ticket's own
  rules; each changed one is in the AI action log (feature `ask`, no `autonomy`) with
  Undo. Sentences are kept 30 days.

## 2026-11-30: Test autonomy before switching it on

Additive. Migration 0102. AI-native plan PR 9 (Feature W2). `GET /me` `ai_features` gains
`simulation` (needs `manage_ai`). Needs nothing new from Cevanos.

- `POST /ai/autonomy/simulate {settings: {kind: {level, limits}}, days (1-30, default 7)}`
  → 202 `{id}`. Needs `manage_ai`; locked without Cevanos (409 `cevanos_not_connected`)
  and while AI is off (409 `ai_off`); not stopped by the daily cap or used-up credits,
  because it makes no Cevanos call. History mode only: the AI actions already stored in
  the period go through the autonomy rules again with the proposed levels and limits
  (kinds not given: as saved). Nothing is changed, sent or queued. One test per
  workspace at a time (409).
- `GET /ai/simulations/{id}` → `{state, mode, settings, period_start, period_end,
  counters: {checked, would_execute, would_ask, would_suggest, would_off, blocked,
  skipped, later_edited, later_rejected, later_undone, by_kind}, samples[≤ 200], ...}`.
  `later_*` count the would-execute ones a person later edited, rejected or undid. The
  ticket's facts (VIP, sentiment, first contact, reopens, team) are as they are now; the
  hour is when the AI proposed it. Never locked.
- `POST /ai/simulations/{id}/cancel` (409 when finished). Kept 30 days.

## 2026-11-29: Today briefing and rules in plain words

Additive. Migration 0101. AI-native plan PR 8 (Features 1 and 5). `GET /me`
`ai_features` gains `briefing` and `nl_rules`. Needs Cevanos `POST /v1/briefings`
(`numbers`, `period_hours` → `text`) and `POST /v1/rules/compose` (`text`, `event`,
`format`, `names` → `rule`, `explanation`, `unsure`, `confidence`).

- `GET /briefing?team_id&cursor` → `{state, built_at, summary, since: {handled,
  solved_alone, handed_over, drafts_ready, auto_actions, undone}, needs_you: [{kind, id,
  ticket_id, title, why, rank, actions: [{label, method, path}]}], next_cursor}`. The list
  is read from CeDesk data each time (approvals waiting for you → SLA breached → SLA due
  soon → low-confidence AI drafts → AI proposals → incidents → failed AI actions (AI
  managers) → other drafts; at most 50, 20 a page), only tickets in your team that are
  yours or nobody's. It loads while Cevanos is down; `state` then says why there is no
  sentence. Opening it queues the sentence at most every 10 minutes (counts only go to
  Cevanos).
- `POST /rules/from-text {text (≤ 500), event?}` → `{rule, explanation, unsure, problems,
  replay_id, replay_note, confidence}`. Needs `settings`, checked before Cevanos is
  asked. Cevanos gets the sentence, the rule format and the team, ticket type and member
  names, never ticket content. The rule goes through the normal checks (anything wrong is
  in `problems`, nothing is created) and, when it passes, a replay on last week's tickets
  starts (`replay_id`; `replay_note` when another replay is running). Nothing is saved.

## 2026-11-29: Replies drafted in advance

Additive. Migration 0100. AI-native plan PR 7 (Feature 2). `GET /me` `ai_features` gains
`drafts_ahead`. Needs Cevanos `POST /v1/drafts` with `customer_text`, `conversation`,
`language`, `candidates`, `examples` → `text`, `confidence`, `sources`.

- About a minute after a customer writes (a new channel ticket, a customer reply, an
  accepted chat), the AI drafts a reply for tickets that wait on you (open or pending,
  the customer wrote last, not merged, not imported). Several messages in that minute: one
  draft. Internal notes never go to Cevanos; card numbers are taken out. It may cite only
  the up to 5 published articles CeDesk found and offered. Nothing is queued without a
  Cevanos connection, while AI is off, or with reply autonomy Off.
- The draft goes through reply autonomy: by default a suggestion (nothing is sent). It is
  sent by itself, labelled, only when reply autonomy is Automatic, confidence is over the
  limit and every safety check passed.
- `GET /tickets/{id}/ai-draft` → `{draft: {id, body, confidence, confidence_band, sources,
  state, ...} | null, state}` (`ready`, `none`, or `locked`/`off`/`paused`/...). Reading
  it never needs Cevanos.
- `POST /tickets/{id}/ai-draft/refresh` → 202 `{job_id}` (needs `reply`; the AI gate
  applies).
- `POST /tickets/{id}/ai-draft/{draft_id}/reject {reason: wrong_facts|tone|not_needed|
  other, note}`.
- `POST /tickets/{id}/messages` gains `ai_draft_id` (replies): sent as drafted (≤ 2 %
  changed) the reply is labelled "Sent by AI" and counts `used`; changed, it is yours and
  counts `edited`. A new customer message makes the waiting draft stale; drafts expire
  after 24 hours.
- Messages from `POST /tickets/{id}/messages` now include `sent_by_ai`, `ai_action_id`.
- A draft is sent once: a second click, or a used draft with a new Idempotency-Key, gets
  409 (the same key gives back the first reply). Approving or rejecting its suggestion in
  `/ai/actions` closes the draft too.

## 2026-11-29: AI autonomy and draft outcomes

Additive. Migration 0099. AI-native plan PR 6 (Feature 4, G6). `GET /me` `ai_features`
gains `autonomy`.

- `GET /ai/autonomy`: per kind of action (`reply`, `note`, `tag`, `priority`, `type`,
  `fields`, `route`, `assign`, `pending`, `close`, `merge`, `refund`): `level` (`off`,
  `suggest`, `ask_first`, `automatic`; default `suggest`), `effective_level` (off without
  Cevanos or while AI is off), `max_level` (`refund`, `merge`: `ask_first`), `limits`,
  `locked`, `etag`, and a 90-day `track_record` (proposed, unchanged, edited, rejected,
  expired, undone %). Needs `reports` or `manage_ai`.
- `PUT /ai/autonomy/{kind} {level, limits}` (If-Match: the `etag`): raising or changing
  limits needs `manage_ai` and a Cevanos connection (409 `cevanos_not_connected`);
  lowering needs `manage_ai` or Supervisor and always works. 422 above `max_level` or for
  a bad limit. Limits: `min_confidence` (default 0.8), `max_amount` + `currency`,
  `never_vip`, `never_negative`, `never_first_contact`, `max_reopens`, `teams`, `hours`
  (UTC). A failed limit or guardrail turns Automatic into Ask first. Audited
  (`autonomy_changed`).
- `POST /ai/actions/{id}/approve {text?}`: carry out a `suggested` or `awaiting_approval`
  action as you; a reply or note may be edited first (then it has no AI label and counts
  as `edited`). 409 when decided already, expired, or the kind was switched Off since.
- `POST /ai/actions/{id}/reject {reason?}`.
- Automatic actions run as "Cevanos AI (automatic)" with only that action's rights; their
  events carry no `by`. Every one is logged, verified and undoable where possible.
- `GET /ai/outcomes?from&to&group_by=kind|team`: used, edited, rejected, expired, undone,
  open. Suggestions nobody acted on expire after 24 hours.
- AI actions gain `outcome`, `outcome_reason`, `outcome_at` (database only for now).

## 2026-11-29: AI action log, Undo and the "sent by AI" label

Additive. Migration 0098. AI-native plan PR 5 (Feature A, G7). Never locked: works without
Cevanos, and while AI is off or paused.

- `GET /ai/actions?ticket_id&feature&state&from&to&cursor&limit`: what the AI did or
  suggested, newest first: `kind`, `state`, `reason`, `confidence`, `sources`, `before`,
  `after`, `reversible`, who decided, `verified_at`, who undid it. With `ticket_id`: anyone
  who may see the ticket; without: `reports` or `manage_ai`.
- `GET /ai/actions/{id}`; `GET /ai/actions/export.csv` (at most 10,000).
- `POST /ai/actions/{id}/undo`: puts back the values the AI changed (tags, priority, type,
  fields, team, assignee, status), as the person pressing it and without Cevanos; an AI
  note is marked withdrawn. 409 `changed_since` (someone changed it since; `details` has
  the value now: Undo never overwrites), 409 `not_reversible` (sent replies, merges,
  refunds, or undone already), 410 `window_passed` (after 7 days). Audited (`undone`).
- AI history outlives its ticket (archive, deletion); a privacy erase blanks its text
  (erase `counts.ai_actions`).
- Messages gain `sent_by_ai` and `ai_action_id` (thread). The portal's `author` adds
  " · Sent by AI" and `sent_by_ai`; a reply email the AI sent says so above the signature.
- Errors may now carry `details` beyond 422 (here: `changed_since`).

## 2026-11-29: AI off switch, guardrails and health

Additive. Migration 0097. AI-native plan PR 4. Never locked: works without Cevanos.

- `GET /ai/off`, `PUT /ai/off {off, reason}`: switch every AI feature off (409 `ai_off`
  everywhere, `GET /me` features `off`, queued AI work cancelled) or back on. Admins and
  Supervisors switch off; only `manage_ai` switches on. Audited (`switched_off`,
  `switched_on`).
- `GET /ai/guardrails`, `PUT /ai/guardrails` (`manage_ai`, audited `guardrails_changed`):
  `link_hosts`, `block_words`, `never_vip`, `never_negative`, `never_first_contact`,
  `max_reopens` (default 2), `max_amount` + `currency` (default none). Every AI answer is
  checked against them before CeDesk uses it: links only to the help center and these
  hosts, no HTML, no `javascript:`/`data:` links, no encoded blobs, no block words, card
  numbers removed; the AI never handles VIPs, upset customers, first contacts or tickets
  reopened too often by itself.
- `GET /ai/health`: `state`, `health` (`ok`, `down`, `credits_exhausted`), `since`,
  `reason`, `next_check_at`, the last credit balance.
- Bell notice `ai_paused` (no ticket) to Admins and roles with `ai`, once when AI pauses
  (Cevanos down, or out of credits).
- Background AI work: switched off → `cancelled`; out of credits → `skipped`; Cevanos down
  → waits for it to come back.

## 2026-11-29: AI usage, limits and the "manage AI" right

Additive. Migration 0096. AI-native plan PR 3. Never locked: works without Cevanos.

- `GET /ai/usage?from&to` (`format=csv` too): AI calls per UTC day and feature (`calls`,
  `failed`, `credits`), today's count, the caps, and the last credit balance Cevanos
  reported. Default the last 30 days, at most a year. Needs `reports` or `manage_ai`.
- `GET /ai/settings`, `PUT /ai/settings {daily_cap, feature_caps}`: the workspace's daily
  cap (default 200) and lower caps for single features (`{"draft": 50}`, keys from `GET /me`
  `ai_features`). Over a feature's cap, that feature is 429 `ai_daily_cap` and `GET /me`
  shows it `paused`; reads of Cevanos's stores are never capped. Changing needs
  `manage_ai`; audited (area `ai`, action `caps_changed`).
- New permission `manage_ai`: Admins, and custom roles with the new right `ai`
  (`POST/PUT /roles` and `GET /roles` gain `ai`, default false). API keys never have it.
- Audit area `ai`.
- Bell notice `ai_low_credits` (no ticket) to Admins and roles with `ai`, once, when the
  balance Cevanos reports falls under 10 % of the highest balance seen; again only after it
  went back over that line. Notification kind `ai_paused` is reserved (PR 4).

## 2026-11-27: AI foundation: AI switched off, paused, capped and recorded

Additive. Migration 0095 (five new tables). AI-native plan PR 2.

- New error codes on every AI route (summary, suggested reply, improve, translate, the AI
  report card, the orders card), checked after the connection:
  - 409 `ai_off`: an Admin switched AI off for the workspace (the switch's route comes later);
  - 503 `ai_unavailable` with `Retry-After`: Cevanos failed 3 times within 5 minutes; AI is
    paused until it answers again (checked every minute);
  - 402 `ai_credits_exhausted`: Cevanos said the workspace has no AI credits left (also
    when Cevanos answers 402 itself); checked again every 15 minutes;
  - 429 `ai_daily_cap` with `Retry-After` (seconds to midnight UTC): today's AI calls are
    used up (default 200 a day).
  Reads of Cevanos's stores and numbers (orders, the real customer, the AI report card)
  spend no credits: they still work when credits or the daily cap run out.
- `GET /me` `ai_state` may now also be `off`, `down`, `credits_exhausted` or `daily_cap`;
  `ai_features` states `off` and `paused` (with `reason`) appear accordingly.
- The control center (`GET /ops/status`) has a new check `ai`: background AI jobs waiting,
  failed in the last 24 hours, and workspaces whose Cevanos is paused.
- To Cevanos: every AI call (summaries, rewrite, translate, drafts) now carries
  `Idempotency-Key: ai:{id}`, and CeDesk reads an answer's optional `meta`
  (`credits_used`, `credits_remaining`, `request_id`) and `GET /v1/me`
  `data.credits_remaining`. Nothing breaks when Cevanos doesn't send them.

## 2026-11-27: AI features listed and locked without Cevanos

Additive. No migration. First step of the AI-native plan (`CEDESK_AI_TOP10_BUILD_PLAN.md`, PR 1).

- `GET /me` gains `ai_state` (`ok`, `not_connected`, `key_unreadable`; later also `off`,
  `down`, `credits_exhausted`) and `ai_features`: every AI feature by key, for the person
  asking, each `{state, reason}`. Keys: the existing `summary`, `improve`, `translate`,
  `draft`, `orders`, `contact`, `ai_report`, and the planned `drafts_ahead`, `autonomy`,
  `handover_insights`, `briefing`, `simulation`, `ask`, `import_mapping`, `nl_rules`,
  `learning`, `weekly_summary`, `help_gaps`, `cross_language`.
- `state` is one of:
  - `available`;
  - `locked`: no working Cevanos connection. Show the feature disabled with `reason`
    ("Available with Cevanos. ..."), not hidden;
  - `no_access`: this person's role, or an API key, can't use it (e.g. a suggested reply for a
    light agent, the AI report for an agent);
  - `not_built`: planned, not in this version. Don't draw it. Each later release switches its
    feature to a real state;
  - later also `off` and `paused`.
- `GET /me` `ai` is now true only when the connection's key can be read too (it was true for
  any saved connection).
- Every AI route goes through one gate (`service/ai_gate.py`). Answers are unchanged: 409
  `cevanos_not_connected` without a connection, 409 `cevanos_refused` for an unreadable key,
  403 for an API key on a feature for people. (AI6, the real customer behind a Cevanos chat,
  has no route: it runs inside the Cevanos handover, which only happens when connected.)

## 2026-11-27: Microsoft 365 mailbox delivery

The worker polls connected inboxes and sends Microsoft-routed replies through Graph.
Email settings show the last poll and receipt times and report when a connection needs
attention. Deploy the API and worker together before enabling the connector.

## 2026-11-26: "Longest waiting" ticket sort

Additive. Migration 0093 (an index only).

- `GET /tickets?sort=waiting`: tickets whose customer waits on us (`waiting_since` set, not
  resolved) first, the one waiting longest on top; then every other ticket, most recently
  updated first. Combine with `waiting=true` for only the waiting ones. Saved views may hold
  `"sort": "waiting"`.
- `GET /tickets` `counts.waiting`: how many unresolved tickets the customer waits on us for
  (what `waiting=true` lists), ignoring the other filters like the other counts.

## 2026-11-25: Connect a support address to Microsoft 365 (step B)

New routes (Admin; `CEDESK_MICROSOFT_CLIENT_ID` and `_SECRET` must be set, else 409):

- `GET /email/microsoft`: `{available, reason}`.
- `POST /email-addresses/{id}/microsoft/connect`: `{authorize_url}`; open it in the browser.
- `DELETE /email-addresses/{id}/microsoft`: disconnect (204).
- `GET /microsoft/consent` and `GET /microsoft/callback`: Microsoft's redirects (no sign-in
  needed, protected by a signed `state`). They end at
  `<app_url>/settings/email?microsoft=<result>&address=<id>`; results: `connected`,
  `denied`, `expired`, `wrong_tenant`, `tenant_taken`, `no_access`, `campaigns`,
  `try_again`, `unavailable`.

`EmailAddressOut` gains `microsoft` (`status`, `status_detail`, `connected_since`,
`last_received_at`, `last_polled_at`; null for a normal address); `forward_to` is null for a
connected address. Migration 0094 (a directory so one Microsoft company belongs to one
workspace). Nothing reads or sends through Microsoft yet (the next step): until then an email
queued for a connected address waits and is retried, and nothing arriving at it is read. Keep
`CEDESK_MICROSOFT_CLIENT_ID` unset until that step is deployed.

## 2026-11-25: Groundwork for Microsoft 365 email (step A)

No new routes. Migration 0092 adds `hd_email_connection` (empty; nothing writes to it yet) and
`hd_email_out.via` / `reply_to`. Nothing changes for any workspace: with no connection every
email is queued and sent exactly as before. The sender is now chosen in one place
(`service/email_route.py`). An address that has a connection (later) will have the forwarding
check refused (409) and cannot be a campaign's From address.

## 2026-11-25: The agent workspace

Additive. Migration 0091.

- `TicketRowOut` and `TicketOut` gain `waiting_since`: since when the customer waits for an
  answer (their first message after the last agent or AI reply; null: not waiting). A
  database trigger keeps it right for every way a message comes or goes.
- `GET /tickets?waiting=true|false`: only (or none of the) unresolved tickets whose customer
  wrote last. Saved views may hold `"waiting"`.
- `GET /tickets/{id}/context`: the side panel in one call: the customer card, their other
  open tickets, the open work on the ticket (tasks, approvals, AI proposals, child tickets,
  incident, possible duplicates), and `needs`, what still holds it, as sentences.

## 2026-11-25: The control center

Additive. Migration 0090.

- `GET /ops/status`: the server's health for its owner (differentiator #10): `overall` and
  one entry per check (`api`, `database` with its migration against the code's, `worker`,
  `virus_scanner`, `disk_uploads`, `disk_database`, `memory`, `cpu`, `backup`, `version`,
  `outbox`, `cost`), each `ok`, `problem` or `skipped` with a sentence and its numbers.
  404 unless `CEDESK_OPS_ADMIN_WORKSPACE` names the caller's workspace and the caller is
  its Admin (signed in, not with a key: 403). Nothing calls home; the update check runs
  only with `CEDESK_OPS_UPDATE_URL`.
- New settings: `CEDESK_OPS_ADMIN_WORKSPACE`, `CEDESK_OPS_MONTHLY_COST`,
  `CEDESK_OPS_BACKUP_STATUS_PATH`, `CEDESK_OPS_UPDATE_URL`, `CEDESK_OPS_DB_DATA_PATH`,
  `CEDESK_GIT_COMMIT`. The api container now also gets `CEDESK_CLAMD_HOST` and mounts
  `deploy/ops` read-only.
- `deploy/backup.sh` writes `deploy/ops/last-backup.json` (`BACKUP_STATUS_DIR`) after every
  run, on success and on failure. The worker records each finished pass
  (`worker_heartbeat`).

## 2026-11-25: The AI agent interface

Additive. Migration 0089.

- API keys gain access `ai_agent` (any AI agent, not only Cevanos; no Cevanos connection or
  credits needed) and `team_ids` (`KeyBody`, `KeyOut`; ai_agent only; empty: every team).
  Such a key reaches `/agent/...` and `GET /me` only (403 elsewhere), at most 120 requests a
  minute per key within the workspace's key budget. Every call is audited (area
  `ai_agent`, ids only).
- Agent routes (contract 1; `X-CeDesk-Agent-Contract: 1` on every answer, another version
  sent is 422): `GET /agent/tickets` (its teams' open and pending tickets, paged), `GET
  /agent/tickets/{id}` (latest 50 customer/agent/AI messages with card numbers taken out,
  no private notes, and a customer card without email or phone), `POST
  /agent/tickets/{id}/proposals` (`reply`, `note` or `field_change`), `GET /agent/proposals`,
  `POST /agent/tickets/{id}/action-requests` (an approval with no named approver), `POST
  /agent/tickets/{id}/handover` (an internal note and back to the team's queue).
- People: `GET /tickets/{id}/proposals`, `POST /proposals/{id}/approve` (optional `text`
  for a reply: `edited_and_sent`; sent or applied the normal way, once: 409 after that),
  `POST /proposals/{id}/reject` (optional `reason`). Undecided proposals expire after 24
  hours (worker).
- Event `proposal.decided` (`proposal: {id, kind, state, key_id}`); webhooks may now also
  listen to `proposal.decided` and `approval.decided`.
- Privacy: proposals are in the customer's export and blanked on erase (`ai_proposals`).
- Developer guide: "The AI agent contract (version 1)"; sample: `scripts/sample_ai_agent.py`.

## 2026-11-25: Incidents

Additive. Migration 0088.

- Incidents (`INC-12`): many tickets about one problem, handled once. New right
  `manage_incidents` for Admins and Supervisors (not a custom-role right yet).
- The worker, every 2 minutes: new open tickets with an active incident's topic or tag join
  it ("Part of INC-12"); then, per workspace, the tickets created in the last
  `window_minutes` (default 60) are counted by triage topic (not "General question") and by
  tag, and a group of `threshold` (default 10) or more that no active incident covers
  becomes a `suggested` incident. Admins and Supervisors get an `incident` notification.
  Nothing is sent to customers. A ticket is in at most one active incident.
- `GET /incidents` (by `state`, paged), `POST /incidents`, `GET /incidents/{id}`, `PATCH
  /incidents/{id}` (title, owner, team, state `open` or `dismissed`), `POST
  /incidents/{id}/tickets`, `DELETE /incidents/{id}/tickets/{ticket_id}`.
- `POST /incidents/{id}/update` `{text, confirm}`: without `confirm`, the number of
  customers it would reach; with it, one normal public reply per ticket (each its own
  transaction), skipping erased customers and merged tickets. At most 2,000 tickets;
  counts against the bulk request budget (429).
- `POST /incidents/{id}/resolve` `{resolve_tickets, final_update?}`: the optional last
  update, then each open ticket resolved the normal way (SLA, CSAT). 422 and nothing done
  when tickets need a resolution receipt (#5).
- `GET /tickets/{id}/incident`: the active incident a ticket is in, for anyone who reads it.
- `GET`/`PUT /incident-settings` (Admin): `threshold` 3-1000, `window_minutes` 10-1440.
- Events `incident.created`, `incident.updated`, `incident.resolved` (no ticket; payload
  `incident: {id, number, label, title, state, tickets}`), also selectable on webhooks.
  Audit area `incidents` (ids and counts only).

## 2026-11-25: One customer, one issue

Additive. Migration 0087.

- `GET /tickets/{id}/possible-duplicates`: the same customer's other open or pending tickets
  from the last `window_days` (default 7) that look like the same issue, at most 5, best
  first, each with a `score` (3 or more: same order number +3, same topic +2, similar
  subject +2, another channel +1) and its `reasons`. Only tickets the caller may see;
  linked, merged, parent and child tickets are left out. Nothing is merged by itself.
- `POST /tickets/{id}/possible-duplicates/{other_id}/dismiss` (204, `change_fields`): the
  pair is never suggested again, from either ticket.
- `POST /tickets/{id}/unmerge` (the rights of a merge): undoes the merge of this ticket within
  30 days. The copies of its messages are removed from the ticket it went into (their files
  go back to the originals), the open tasks, waiting approvals and loose files that moved
  come back, and it gets its status from before the merge. 409 when it isn't merged, the
  merge is older than 30 days or older than this change (no record), a customer on either
  ticket was erased, or the ticket it went into was merged again. Audited (`tickets`,
  `unmerged`, ids and counts only).
- `GET /tickets/{id}/issue`: the ticket with its linked, child and merged-in tickets: one
  `status`, one `owner` (the assignee of the oldest open ticket), the `tickets`, and one
  timeline of their messages (newest first, paged with `cursor`, no system lines). A ticket
  merged into this one has its messages here once (as copies).
- `PUT /tickets/{id}/issue/owner` with `{assignee_id}`: assigns every open ticket of the
  issue the normal way. If the caller can't change one, none changes (403).
- `TriageSettingsIn` / `TriageSettingsOut` gain `duplicate_window_days` (1-30). Left out of
  a `PUT`, the current value stays.
- Every merge now keeps a record (`hd_merge`, ids only) so it can be undone. Merges made
  before this change can't be undone.

## 2026-11-24: Fixes to resolution receipts and the portal (review)

No new routes. No migration.

- A macro that resolves a ticket is refused (422) where a resolution receipt is required
  for the ticket's team, as a status change or bulk change already was; nothing the
  macro did is kept. Its `ticket.resolved` event now has `"resolution": null` like the
  other resolves without a receipt.
- A receipt belongs to the resolve it was given with. Once the ticket is reopened, or
  resolved again without a new receipt, the old one is no longer shown on the ticket
  (`resolution` null, `GET .../resolution` 404), in the portal or in the Resolutions
  report. It stays in the privacy export, and a new receipt replaces it.
- `PATCH`/Verify on a receipt of a ticket that isn't resolved: 409 (it was 404 when the
  receipt was missing too).
- `PUT /portal-settings` without `show_owner` keeps its value (it went back to true).
- Restore: `deploy/restore.sh` makes the `cedesk_reporting` role before restoring, so a
  backup taken after `cedesk reporting-user create` restores on a new server.

## 2026-11-24: Where a ticket stands, in the customer portal

Additive. Migration 0082.

- `PortalTicketRow` and `PortalTicketOut` (`GET /portal/tickets`, `GET
  /portal/tickets/{id}`) gain:
  - `owner_first_name`: the assignee's first name, or the team's name (unassigned, or
    names hidden); null when nobody has it. Never an email address.
  - `pending_step`: "Waiting on you" when Pending; on a resolved ticket, the resolution
    receipt's `pending_item`.
  - `outcome`: on a resolved ticket, the receipt's `result` once verified (by the agent,
    Shopify or Stripe); else null.
- `/portal-settings` gains `show_owner` (default true). Off: the team's name instead of
  a person's. Audited with the other portal settings. Saving the settings without it
  sets it back to true.
- A receipt's `pending_item` and verified `result` are now shown to the customer.

## 2026-11-24: Resolution receipts

Additive. Migration 0081. Off by default: nothing changes until an Admin turns it on.

- `GET/PUT /resolution-receipts` (Settings; audited): `mode` is `off` (default),
  `optional` or `required`; `required_teams` limits `required` to some teams (empty: every
  team).
- `POST /tickets/{id}/resolve` takes an optional body `{"resolution": {...}}`:
  `action_taken` (needed), `request`, `result`, `verified` (`unverified` or `agent`),
  `customer_notified` (null: yes when a reply went out in the 24 hours before),
  `pending_item`. With `required` for the ticket's team, resolving without one is 422,
  also through `PATCH /tickets/{id}` and bulk `set_status`; automatic closes never need
  one. With receipts `off`, a receipt sent is 422. A new resolve after a reopen replaces
  the receipt (audited, without its text).
- `GET /tickets/{id}/resolution`; `PATCH /tickets/{id}/resolution` (only the keys sent;
  while resolved, for 7 days; audited with field names only).
- `POST /tickets/{id}/resolution/verify` with `order_id` or `payment_id`: reads the
  Shopify order or Stripe payment (read-only) and sets `result`, `verified`
  (`shopify`/`stripe`) and `verified_at`.
- `TicketOut.resolution`: the receipt, or null.
- `ticket.resolved` events carry `resolution`: `verified`, `verified_at`,
  `customer_notified`, `pending` (true/false), never the receipt's text; null without one.
- `GET /reports/resolutions` (Supervisor, Admin; `format=csv`): resolved vs. with a
  receipt vs. verified (by agent, Shopify, Stripe), with a pending item, customer told;
  per team and per assignee.
- Audit area `resolutions`. The privacy export and the retention export include the
  receipt; the privacy erase blanks its text.

## 2026-11-24: Reporting views for BI tools, and read-only reporting logins

No API change. Migration 0080. New CLI command.

- Migration 0080: a `reporting` schema of read-only views (`tickets`, `messages`, `csat`,
  `members`, `teams`, `team_members`, `ticket_types`, `workspaces`) without personal data
  (no subjects, message text, CSAT comments, tags, custom fields, or names and emails of
  people); `hd_reporting_access`; one read-only row-level policy per table the views read.
  The app's connection is unchanged.
- `cedesk reporting-user create report_<name> (--workspace <address> | --all)`, `drop`,
  `list`: a database login for a BI tool that reads those views only, read-only, 5
  connections, 60 s a query. Needs `CEDESK_ADMIN_DATABASE_URL` (the database superuser),
  for the command only; the password is asked at a prompt and sent as a SCRAM hash.
- How to connect Metabase or Power BI: `docs/REPORTING_DATABASE.md`.

## 2026-11-24: Replay a rule or workflow on past tickets; restore an older workflow version

New routes, Admin only. Migration 0079 (`hd_rule_replay`). No change to existing routes.

- `POST /rules/replay` (an unsaved rule, as in `POST /rules/test`) and
  `POST /rules/{rule_id}/replay` (a saved rule, on or off), body `{"ticket_limit": 1-1000}`
  (default 500): **202** with the replay. The worker tries it on the newest tickets, 100
  at a time, with the same code as test mode. Nothing on a ticket changes; nothing is
  sent, queued or logged. **409** while another replay is queued or running in the
  workspace.
- `POST /flows/{flow_id}/replay`, body `{"ticket_limit", "version"?}`: a workflow's current
  or an older version, walked up to its first wait (`would_wait`).
- `GET /replays/{replay_id}`: `state` (queued, running, done, failed, cancelled), a
  `summary` line, `checked`, `matched`, `would_change`, `would_wait`, `conflicts`, up to
  200 `samples` (ticket, the changes field by field, every line it would write) and up to
  200 `conflict_samples` (another enabled rule setting status, priority, type or team to
  something else; `winner` is the later one in run order). Poll it while it runs.
- `POST /replays/{replay_id}/cancel`: stops it; what it found so far stays. **409** when it
  has finished.
- `POST /flows/{flow_id}/versions/{version}/restore`: the older graph becomes a new
  version (history is never rewritten; audit area `flows`, action `restored`). **404** for
  a version the workflow never had; **409** when it is the current graph already.
- Finished replays are kept 30 days.

## 2026-11-24: Before and after a migration: the pre-migration report and the cutover checklist

New routes, Admin only. No migration. No change to existing routes.

- `GET /imports/connections/{connection_id}/report`: before importing, what will import
  (with the source's counts), what needs setting up in CeDesk (agents, teams for unmatched
  groups, rules, views, email addresses, business hours) and what this source can't give
  CeDesk. Each item is `imports`, `needs_setup` or `cannot_move`; `totals` counts them;
  `warnings` are the source's own, as in discover. Saves nothing; the source is asked like
  discover. **409** for a closed connection; **422** / **503** when the source refuses or
  can't be reached.
- `GET /imports/runs/{run_id}/cutover`: before go-live, seven checks (`import_finished`,
  `counts_match`, `no_open_failures`, `sync_fresh`, `agents_matched`, `teams_set`,
  `email_ready`), each `ok`, `problem` or `skipped`, with what to do. `ready` is true when
  no check is a problem. Read from CeDesk only. **404** for an unknown run.
- How to use both, and how to roll back: `docs/imports/GO_LIVE_AND_ROLLBACK.md`.

## 2026-11-23: No survey email to Cevanos chat customers, even with their real address

Fix. No API change; no migration.

The satisfaction survey email skipped a Cevanos chat's customer only by their placeholder
address (`chat-…@cevanos.invalid`). Since a handover fills in the customer's real name
and email from Cevanos (AI6), resolving such a ticket would have emailed them a survey,
on top of the rating the Cevanos widget asks for in the chat. Now a ticket that came from
a Cevanos chat (handed over or converted) never gets the survey email, whatever its
customer's address.

## 2026-11-23: The archive age and retention each say when they were changed

Fix. No new routes or fields. Migration 0078.

- `GET` / `PUT /archive/settings`: `updated_at` and `updated_by_name` are now the archive
  age's own (when it was last saved, and by whom). They were shared with retention, so
  saving the archive age made the Retention card say retention had just been changed.
- `GET` / `PUT /retention`: `updated_at` and `updated_by_name` move only when retention is
  saved. Both are null when only the archive age has been saved so far.
- Migration 0078 fills both from each setting's latest change in the audit log (area
  `archive` or `retention`, action `changed`).
- `PUT /retention` with `closed_ticket_days` outside 30 to 3650 is still **422**, now with
  the message "Keep resolved tickets 30 to 3650 days, or for good (null)." instead of the
  validator's "Input should be greater than or equal to 30". The schema no longer has
  `minimum` / `maximum` on that field; its description gives the range.

## 2026-11-23: Team report: first-reply SLA met per team

Additive. In `GET /reports/team`, each row of `teams` gains `first_reply_sla_met_percent`
(null when none of that team's tickets was measured) and `first_reply_sla_measured`. They
follow the summary's rule: of the team's tickets created in the period (not imported, not
merged) whose first-reply clock stopped or ran out, the share answered in time. A ticket
still within its first-reply time counts nowhere yet. The CSV's Teams table gains the
same two columns. No migration.

## 2026-11-23: Help center: languages, SEO controls, custom domain

Additive only: new routes and fields; nothing existing changed shape (the public routes called
without `locale` answer as before, with extra fields). Migrations 0083-0086. Feature-gap plan
phase 4 (4.1, 4.2, 4.3). No new permission: agents read (drafts too), the public reads what is
published, every write is Admin (Settings), like articles and categories today. New audit area:
`help_domain` (the others stay under `help_center`).

- **Languages (4.1).** The article row is the workspace's *default-language* version; every
  other language is a translation beside it. `GET|PUT /help-center/settings` holds the
  `default_locale` (starts `en`); changing it is **409** while any article has a translation in
  the new default. `GET /articles/{id}/translations`, `PUT|DELETE
  /articles/{id}/translations/{locale}` (a PUT makes or replaces one: `title`, `body`, `status`;
  up to 40 per article; the default language is **422**: edit the article). Codes are like `hi`
  or `pt-br`, stored lower-case. A translation shows publicly only when the article **and** the
  translation are published. `GET /articles` rows gain `locales`, and the list a
  `missing_locale` filter ("what still needs a Hindi version"). Categories gain
  `name_translations` (`{locale: name}`), set with `PUT|DELETE
  /article-categories/{id}/translations/{locale}`.
- **Public routes take `locale`.** `GET /public/{workspace}/articles` and `.../{id}` show each
  article in that language when it has a published translation, else in the base language
  (`pt-br`, then `pt`), else the default. Rows and the article carry `locale` (what is shown);
  the article adds `fallback` (true when it is not what was asked), `default_locale` and
  `available_locales` (for a language switcher); the list adds `default_locale` and `locale`.
  Search in a language searches that language's text, and the default text of articles with no
  published translation, so a draft translation never hides an article. A bad code is **422**.
  `POST .../vote` takes an optional `locale` (the page voted on); a visitor still has one vote
  per article.
- **SEO (4.3).** Articles and translations gain `slug`, `meta_title` (120), `meta_description`
  (320) and `canonical_url` (https), sent on create, `PATCH`, or the translation `PUT` (a PUT
  replaces them all); `suggested_slug` is made from the title (null when it gives none, as for
  a Hindi title). The slug is cosmetic: a page is `/help/{id}/{slug}`, the id decides which
  article, so slugs need not be unique and changing one breaks no link. The canonical address
  belongs to its own language only: a translation without one is its own canonical page. Public
  answers carry these fields plus `alternates` (`[{locale, slug}]`, every published language, for
  `hreflang`). The settings gain `seo_indexable` (**false** until an Admin turns it on); the
  public help center answers `indexable`. New `GET /public/{workspace}/sitemap`: one entry per
  published article and language (`id`, `locale`, `slug`, `updated_at`, `alternates`), empty
  while not indexable, at most 10,000 articles (`truncated`), `Cache-Control: public,
  max-age=300`. Meta tags, `sitemap.xml` and `robots.txt` are the frontend's.
- **Custom domain (4.2), off until `CEDESK_TLS_ASK_KEY` is set.** `GET|PUT|DELETE
  /help-center/domain`, `POST /help-center/domain/check` (Admin): register `help.example.com`,
  publish the TXT record shown (`dns`: `_cedesk-verify.<domain>` = `cedesk-verify=<token>`, and
  a CNAME when `CEDESK_HELP_CNAME_TARGET` is set), then check. Only a **verified** domain is
  served. One domain per workspace; several workspaces may hold the same domain as pending, the
  first to prove it wins (**409** for the others); the platform's own hosts are **422**. The
  worker re-reads each verified domain daily and sends it back to pending after 3 failed daily
  checks in a row (pressing Check shows a missing record but never counts toward that, so a few
  clicks while DNS is being moved cannot take a domain down). `GET /public-hosts/{host}` (no
  sign-in) answers `{workspace, default_locale}` for a verified host, cacheable for 60 seconds:
  the frontend maps `Host` to a workspace with it. The route Caddy asks before
  getting a certificate, `GET /internal/tls-ask`, exists only with the key and is not in this
  file. See `deploy/README.md`.
- **Settings.** `CEDESK_TLS_ASK_KEY`, `CEDESK_HELP_CNAME_TARGET` (both empty = off); in
  `docs/SETTINGS.md`.
- **Accents and codes (0086).** Help center search ignores accents: `cafe` finds "Café", and
  `oublie` finds "oublié" (the `unaccent` extension; scripts without accent rules, such as Hindi
  or Japanese, are unchanged). A language code may now have a script and a region (`zh-hant-tw`,
  `sr-latn-rs`); a missing one falls back one step at a time (`zh-hant-tw`, then `zh-hant`, then
  `zh`, then the default). Titles, bodies and names are stored in the composed Unicode form, so
  text pasted in the decomposed form is found by search. Migration 0086 refuses to go down while
  a three-part code is stored.
- **Going back.** Migration 0083 refuses to go down while a translation exists (delete them
  first); 0084 and 0085 drop their columns and tables.

## 2026-11-22: Reporting follow-ups

No new routes or fields; no migration.

- `DELETE /reports/saved/{id}` is now **409** while another member's scheduled report sends
  it (as unsharing already was). The report owner's own schedules still go with it; each is
  audited (area `report_schedules`, action `deleted`, detail the report id), and the report's
  own `deleted` entry counts them (`schedules`).
- It is also **409** while the report is a card on a shared dashboard or on another member's
  dashboard. Cards on the owner's own personal dashboards still go with it; each dashboard is
  audited (area `dashboards`, action `changed`, detail the report id), and the report's
  `deleted` entry counts them (`dashboard_cards`).
- A dashboard card whose saved report you can no longer see (its owner unshared it) is
  labelled `Report not available` instead of showing the report's name; running it stays 404.
- Scheduled report emails: the worker holds each pass to `CEDESK_REPORT_SCHEDULE_BUDGET_SECONDS`
  (20) with workspaces taking turns, and each scheduled query to
  `CEDESK_REPORT_SCHEDULE_TIMEOUT_SECONDS` (5; `CEDESK_REPORT_TIMEOUT_SECONDS` is now the API's
  only). A schedule that fails while sending is marked with the reason and moves to its next
  time; the others in the workspace still go out.

## 2026-11-21: Reporting: trends and breakdowns, custom and saved reports, dashboards, live view, scheduled email

Additive only: new routes and fields; nothing existing changed shape. Migrations 0073-0077.
Feature-gap plan phase 3. No new permission: everything needs `reports` (Supervisor, Admin, a
custom role with the reports right); sharing a saved report or dashboard needs `share_views`;
an Admin (`settings`) also sees and changes every schedule. New audit areas: `reports`,
`dashboards`, `report_schedules` (ids and counts only). New settings
`CEDESK_REPORT_TIMEOUT_SECONDS` (10) and `CEDESK_REPORT_CONCURRENCY` (4).

- **Backlog over time.** The worker writes one snapshot per workspace, per team and day
  (`hd_backlog_snapshot`, at the first pass after the workspace's local day ended; kept 3
  years). `GET /reports/backlog?from&to&team_id` lists `{day, open, pending, breaching}`;
  history starts when this ships, and a day the worker was down is missing.
- **Trends and breakdowns, custom reports.** `GET /reports/options` lists the metrics
  (created, resolved, avg first response, avg resolution, CSAT average and count, reopen rate,
  time logged, open_now, backlog), groupings (day, week, month, team, assignee, priority,
  type, channel, tag, topic, sentiment), filters, preset ranges and 19 built-in reports.
  `POST /reports/run {preset | definition}` runs one (`?format=csv` too): time series are
  zero-filled in the workspace's time zone (weeks start Monday), other groupings keep the
  biggest 50. Definitions use fixed lists only (unknown keys are 422); a run over
  `CEDESK_REPORT_TIMEOUT_SECONDS` is 422 "narrow the range", more than
  `CEDESK_REPORT_CONCURRENCY` at once per API process wait about 5 s then answer 429.
  `incomplete` warns that a range reaches back past the archive age. `GET /reports/ai` and the
  new routes have `format=csv`.
- **Saved reports.** `GET|POST /reports/saved`, `GET|PATCH|DELETE /reports/saved/{id}`,
  `POST /reports/saved/{id}/run`: a name, a definition with a *preset* range, personal or
  shared (50 each, 100 shared). They run under the viewer's own team scope.
- **Dashboards.** `GET|POST /dashboards`, `GET|PATCH|DELETE /dashboards/{id}`,
  `POST /dashboards/{id}/cards/{card_id}/run` (optional `range` and `team_id` for every card).
  Up to 20 cards, each a saved report or a built-in one. A shared dashboard holds only
  built-in and shared reports; unsharing a report on one is 409.
- **Live view.** `GET /reports/live`: open, pending, snoozed, past-SLA and SLA-due-soon counts
  per team, the 50 tickets waiting longest for a first reply, the 20 soonest due, agents by
  status. Shared for about 5 s between viewers.
- **Scheduled email.** `GET|POST /report-schedules`, `GET|PATCH|DELETE /report-schedules/{id}`,
  `POST /report-schedules/{id}/leave`. Daily, weekly or monthly at an hour of the workspace's
  day, to up to 10 members (never free addresses), one plain-text email each. The worker
  checks every recipient and the owner at every send and sends once after an outage.

## 2026-11-20: Email campaigns, unsubscribe and the suppression list

Additive only: new routes, one new outcome on `POST /inbound/email` (`bounce`), new
settings. Migrations 0071-0072. Feature-gap plan phase 6. Every signed-in route needs the
new right `manage_campaigns` (Admins only; never a custom role, never an API key: 403).
New audit area `campaigns` (created, changed, deleted, test_sent, scheduled, sent,
started, finished, failed, cancelled, paused, resumed, results_exported,
settings_changed, suppression_added, suppression_removed): ids and counts only, never an
address or the email's text.

- **Settings.** `GET|PUT /campaigns/settings {postal_address}`: the postal address every
  campaign email's footer shows (10-300 characters). No campaign can be sent without it.
  The answer also shows the server's caps (`max_recipients`, `daily_cap`, `per_minute`).
- **Suppression list.** `GET /suppressions?reason=&email=&cursor=&limit=` (newest first,
  `counts` per reason; `email` looks up one address exactly), `POST /suppressions {email,
  note}` (reason `manual`; 409 if already on it), `POST /suppressions/{id}/remove
  {confirm_consent, justification}`. Reasons: `unsubscribed`, `hard_bounce`, `complaint`,
  `manual`, `erased`. `manual` and `hard_bounce` come off freely; `unsubscribed` and
  `complaint` only with `confirm_consent: true` and a 10+ character justification (kept in
  the audit log, addresses hidden); an erased customer's entry (`email` null) never (409).
  Only campaigns read the list: ticket replies and other transactional email still go.
- **Campaigns.** `GET /campaigns?state=`, `POST /campaigns {name, segment_id, subject,
  body, from_address_id, track_opens}`, `GET|PATCH|DELETE /campaigns/{id}` (PATCH and
  DELETE: drafts only, else 409). `CampaignOut` has `state` (draft, scheduled, sending,
  paused, sent, cancelled, failed), `stats` and, for a draft, `problems` (what blocks a
  send). The body is reply/macro text with the same placeholders and a little Markdown
  (paragraphs, `#` headings, lists, bold, italics, links); raw HTML shows as text.
- **Before sending.** `GET /campaigns/{id}/audience` (in segment, not mailable,
  suppressed, recipients, sent in 24 h, queued, caps, `problem`); `POST
  /campaigns/{id}/preview {contact_id?}` (subject, text, html for one customer); `POST
  /campaigns/{id}/test` (202: to the signed-in Admin only, `[Test]` subject; 20 an hour).
- **Sending.** `POST /campaigns/{id}/send {confirm: true, scheduled_at?}`: 422 unless
  confirmed and ready (subject, body, segment, a support address with the forwarding check
  passed and SPF and DKIM `ok` in its last DNS check, the postal address, an https public
  address outside dev) and within the caps (`CEDESK_CAMPAIGN_MAX_RECIPIENTS` per campaign,
  default 5000; `CEDESK_CAMPAIGN_DAILY_CAP` per workspace per 24 h, default 10000).
  Recipients are copied from the segment when it starts (erased, placeholder, role and
  support addresses and suppressed customers left out). The worker sends at most
  `CEDESK_CAMPAIGN_PER_MINUTE` (default 60) a minute per workspace, each recipient at most
  once. `POST /campaigns/{id}/cancel` (scheduled: back to draft; sending or paused:
  `cancelled`), `/pause`, `/resume`. Over 5% hard bounces after 50 sent pauses it.
- **Results.** `GET /campaigns/{id}/stats`, `GET /campaigns/{id}/recipients?status=`
  (a status, or `opened`, `unsubscribed`, `complained`; paged by address), `GET
  /campaigns/{id}/recipients/export` (CSV, audited).
- **Public, no sign-in.** `GET /public/unsubscribe/{token}` (`workspace_name`, null for an
  unknown link; `unsubscribed`), `POST /public/unsubscribe/{token}` (always 200, the same
  answer; also RFC 8058 one-click from the `List-Unsubscribe` header), `GET
  /public/open/{token}` (always a 1x1 GIF; counts opens when the campaign tracks them).
  Their own per-IP limit, `CEDESK_UNSUBSCRIBE_LIMIT` (default 600 per 10 minutes).
- **Email in.** A bounce (RFC 3464) or spam report (ARF) about a campaign email, matched
  by the original Message-ID, answers `outcome: "bounce"` and makes no ticket; a hard
  bounce or complaint puts the address on the suppression list.
- **Privacy.** The export has `campaign_emails` and `suppression_list`; erase clears the
  address and name on their campaign rows (counts stay) and keeps each of their addresses
  on the suppression list as a hash only (counts `campaign_emails`, `suppression_kept`).

## 2026-11-20: Automation: richer rules, workflows with waits, safeguards, test mode, run log

Additive only: new routes and fields; nothing existing changed shape (rules saved before
keep their format and run as before). Migrations 0069-0070. Feature-gap plan phase 5
(5.1, 5.2, 5.3, 5.5; the bot inbox, 5.4, is not in it). Everything here needs the
`settings` right (Admin; a custom role with the settings right). A rule or workflow that
calls a webhook can only be saved or changed by an Admin signed in (not an API key), as
webhooks themselves. New audit area `flows` (created, changed, enabled, disabled, deleted,
run_cancelled); rules stay under `rules`.

- **Rules: new event and conditions.** Event `snooze_ended` (the worker reopened a snoozed
  ticket). Conditions `contact_field {key, op, value}` (op: equals, not_equals, is_set,
  not_set, contains, more_than, less_than; checked against the field's kind),
  `contact_vip {value}`, `contact_in_segment {segment_ids, negate}`, `time_since {of:
  customer_reply|agent_reply, op: more_than|less_than, minutes}` (no reply yet: since the
  ticket was created), `snoozed {value}`, `has_followers {value}`.
- **Rules: new actions.** `snooze {minutes}` (only when the ticket ends Pending),
  `add_follower {member_id}`, `send_email {body}` (a message from the workspace with
  `{{customer.first_name}}`-style placeholders; emailed on email and web-form tickets;
  skipped for an erased customer; does not stop the first-reply SLA clock),
  `call_webhook {webhook_id}` (queues one delivery to an existing webhook, event
  `automation.webhook`, signed, retried and SSRF-checked like every webhook; body:
  `automation {kind, id, name, run_id}` and the ticket brief; never on demo tickets).
- **Rules: limits.** `max_runs_per_hour` (1-100000, default 1000) and `max_runs_per_day`
  (1-1000000, default 10000, not below the hourly one) on `POST|PUT|PATCH /rules` and in
  `RuleOut`.
- **Safeguards.** A run is blocked (logged, nothing changed) past 5 levels of automations
  answering each other on a ticket (an automatic email or snooze causing the next event
  within 10 minutes), after 20 runs of one rule or workflow on one ticket in 24 hours, or
  past its hourly or daily limit. Blocked runs don't count toward the limits.
- **Test mode.** `POST /rules/{id}/test {ticket_id}` and `POST /rules/test {ticket_id,
  rule: {event, conditions, actions}}`: each condition matched or not, what each action
  would write, `ticket_after`, and (saved rules) the safeguard that would block it.
  `POST /flows/{id}/test {ticket_id}` and `POST /flows/test {ticket_id, graph}`: the
  `steps` it would take until its first wait, `would_wait`, `ticket_after`, `blocked`.
  Nothing is changed, sent or logged.
- **Workflows.** `GET|POST /flows`, `GET|PATCH|DELETE /flows/{id}`,
  `GET /flows/{id}/versions`, `POST /flows/validate {graph}` (200 `{valid, trigger,
  error}`; shape only). A graph is `{nodes, edges}`: one `trigger` node (`event`),
  `condition` nodes (`conditions`, out by `yes`/`no`), `action` nodes (one rule `action`),
  `wait` nodes (`minutes` 1-43200, optional `until: "customer_replied"`, out by `next`, or
  `replied`/`timeout`). Edges `{from, to, when}`. Every node reachable, one edge per way
  out, loops only through a wait, at most 50 nodes and 100 edges, 50 workflows. Nodes may
  carry `position` and `label`. 422 with the first problem; 409 for a name in use.
  Workflows start turned off. A changed graph is a new `version`; waiting runs finish on
  the version they started on. Turning one off or deleting it cancels its waiting runs.
  Workflows run after the rules on the same events, in one save.
- **Waits.** The worker moves due runs on once a minute (each run once). A customer
  reply moves runs waiting `until: customer_replied` on by `replied`; otherwise `timeout`
  when the minutes pass. A run waiting on a ticket that was resolved (and no reply), merged
  or whose workflow is off is cancelled when it comes due.
- **Catalog.** `GET /automation/catalog`: triggers, conditions, actions (each with a JSON
  schema of its parameters), node types and their ways out, and the limits.
- **Run log.** `GET /automation/runs?rule_id=&flow_id=&ticket_id=&state=&trigger=&cursor=
  &limit=` (newest first, cursor paging), `GET /automation/runs/{id}`,
  `POST /automation/runs/{id}/cancel` (a waiting run; 409 otherwise). A run: kind (rule or
  flow), name, ticket, trigger, state (done, waiting, cancelled, blocked, failed), result,
  steps, depth, resume time. No message text, email body, webhook URL or secret. Finished
  runs are kept 30 days.
- **Privacy.** The export has `automation_runs` (per ticket: automation, trigger, state,
  result, time). Erase cancels the customer's waiting runs (`automation_runs_cancelled` in
  the counts).

## 2026-11-20: Contacts: list and search, notes, custom attributes, merge, CSV, segments, timeline

Additive only: new routes and fields; nothing existing changed shape. Migrations 0065-0068.
Feature-gap plan phase 2. New permissions (`GET /me` lists them in `actions`):
`manage_contacts` (Admin; a custom role with the settings right), `merge_contacts` and
`manage_segments` (Admin, Supervisor; a custom role with the settings right),
`export_contacts` (Admin only: never a custom role or an API key). Reading contacts and
notes uses `read_ticket` (a Light agent too), adding a note `private_note`, setting
attribute values `change_fields`. New audit areas: `contacts`, `contact_fields`,
`segments`; contact entries name the customer by id only and never hold a note's words, an
attribute's value or an address.

- **Contact list.** `GET /contacts?q=&sort=name|recent|tickets&vip=&has_open=&created_from=
  &created_to=&attr=key:value&cursor=&limit=`. `q` matches name, email (also merged-in
  addresses), phone and organization. Rows: profile, `ticket_count`, `open_ticket_count`,
  `last_activity_at`, `other_emails`, `attributes`. Cursor paging as the ticket list.
  Erased customers are left out. `GET /contacts/{id}`: the same plus `erased_at`, CSAT,
  `note_count`, the newest 5 `notes` and the workspace's contact `fields` (for the
  customer page and a ticket's Customer tab, via the ticket's `contact.id`).
- **Notes.** `GET|POST /contacts/{id}/notes`, `PATCH|DELETE /contacts/{id}/notes/{note_id}`.
  Private (customers never see them), 1-5000 characters. Author or `manage_contacts` to
  change or delete (403 otherwise); `can_edit` says which. Audited by note id.
- **Contact fields and values.** `GET|POST /contact-fields`, `PATCH|DELETE
  /contact-fields/{id}` (`manage_contacts`). Kinds: text, number, date (YYYY-MM-DD), select
  (with options), checkbox. Key and kind never change. Deleting one removes every value;
  409 while a segment filters on it. `PUT /contacts/{id}/attributes {attributes}` sets
  values (null or "" clears one), checked by kind (422).
- **Merge.** `POST /contacts/{id}/merge-preview {duplicate_id}` (changes nothing): moves,
  conflicts (survivor wins), the result, `can_merge`, `blocked`, `warnings`.
  `POST /contacts/{id}/merge {duplicate_id, confirm: true}`: tickets (archived too),
  ratings, notes and addresses move to `{id}`; it takes a phone, organization or attribute
  value it lacks, VIP if either is, and the earlier "customer since"; the duplicate is
  deleted and its portal sign-ins end. Its address becomes an `other_emails` entry: new
  mail, tickets, imports and portal sign-ins from it find the survivor. 409 for an erased
  customer or a duplicate with privacy requests; 422 without `confirm`. Can't be undone.
- **CSV import.** `POST /contacts/import?dry_run=true|false&on_existing=fill_blanks|
  overwrite|skip&mapping={json}`; the body is the CSV file (UTF-8), at most 2 MB (413) and
  5,000 rows. Matched by email; per-row errors by line; one transaction. Answer:
  `headers`, `mapping` used, `rows`, `created`, `updated`, `unchanged`, `errors`.
- **CSV export.** `GET /contacts/export` with the list's filters: a CSV file (BOM,
  formula-safe cells), at most 50,000 rows (413). `export_contacts`; audited with the row
  count (a search only as `search: true`).
- **Segments.** `GET|POST /segments`, `GET|PATCH|DELETE /segments/{id}` (`GET` adds
  `contact_count`), `GET /segments/{id}/contacts` (rows and paging as `GET /contacts`).
  Filters are `GET /contacts`' own (q, sort, vip, has_open, created_from, created_to,
  attributes), checked with its rules. Who is in one is worked out when read.
- **Timeline.** `GET /contacts/{id}/timeline?kind=&cursor=&limit=`: ticket_created,
  ticket_resolved, message (public only), csat, note, merge; newest first; ticket items
  follow a team-only role's scope.
- **Privacy.** `POST /privacy/export` also finds a customer by a merged-in address, and the
  file adds `customer.other_emails`, `customer.attributes`, `contact_notes` and
  `merged_customers`. `POST /privacy/erase` also deletes their contact notes, attribute
  values and merged-in addresses (each scrubbed like their own address) and blanks the
  names and addresses in their merge history; new `counts` keys `contact_notes`,
  `other_emails`, `attributes`, `merge_history`.
- **API keys.** `/contacts/*` was already a read-write key area: a read-write key lists,
  reads, notes and sets values; importing and merging need an admin key; the export never
  works with a key. `contact-fields` and `segments` are not open to keys.

## 2026-11-20: Agent inbox tools: snooze, saved views, bulk changes, auto-close, followers, transcript

Additive only: new routes and fields; nothing existing changed shape. Migrations 0061-0064.
Feature-gap plan phase 1. New permissions (`GET /me` lists them in `actions`):
`bulk_edit` (Admin, Supervisor, Agent; every custom role), `share_views` (Admin,
Supervisor; a custom role with the settings right), `send_transcript` (Admin, Supervisor,
Agent; a custom role with the reply right). New audit areas: `tickets`, `views`,
`auto_close`. New notification kinds: `snooze_ended`, `following`.

- **Snooze.** `POST /tickets/{id}/snooze` `{until}` puts the ticket in Pending until then
  (1 minute to 1 year ahead, with a time zone); `DELETE /tickets/{id}/snooze` reopens it
  now. Same rights and `If-Match` as `PATCH /tickets/{id}`; 409 on a resolved ticket. The
  worker reopens it at the time (once a minute) and tells the assignee (`snooze_ended`)
  and followers; a customer reply wakes it early; any other status change ends it.
  - Tickets (list and detail) have `snoozed_until` (null: not snoozed).
  - `GET /tickets?snoozed=true|false` (only snoozed / none of them); `counts.snoozed`.
  - `ticket.updated` lists `snoozed_until` in `changes` when it changed.
- **Saved views.** `GET /views`, `POST /views`, `GET|PATCH|DELETE /views/{id}`. A view
  is `{name, filters, shared}`; `filters` holds only `GET /tickets` parameters (status,
  scope, priority, team, q, sort, imported, snoozed), checked with the list's own rules
  (422 otherwise). Personal views: owner only (404 for anyone else, Admins too). Shared
  views: everyone sees them; `share_views` to make, change, delete, share or unshare.
  Audited (area `views`). API keys can't use `/views`.
- **Bulk changes.** `POST /tickets/bulk` `{ticket_ids (1-100), action, value}`; actions
  assign, set_team, set_status, set_priority, add_tags, remove_tags, snooze, unsnooze.
  Each ticket goes through the single-edit path with its own checks and transaction;
  answer 200 with a result per ticket (`ok`, `error {code, message}`), `succeeded`,
  `failed`. Needs `bulk_edit`; 10 requests a minute per person (429). One audit entry per
  request (area `tickets`).
- **Auto-close.** `GET|PUT /auto-close` `{enabled, after_days (1-365), notice}` (Settings
  right; audited, area `auto_close`); off by default. Daily, Pending tickets with no
  customer reply and no change for `after_days` are resolved (notice first, as a reply
  from the workspace); never snoozed, handover-waiting, approval-waiting, open-child,
  merged or imported tickets. Each close: a line, `ticket.resolved` (so the CSAT survey),
  followers told, an audit entry (area `tickets`, by "Auto-close").
- **Followers.** `GET /tickets/{id}/followers`, `POST /tickets/{id}/followers`
  `{member_id}`, `DELETE /tickets/{id}/followers/{member_id}`; answers `{followers,
  following}`. Yourself: read right; someone else: the right to change the ticket.
  Assigned and @mentioned members follow automatically. Followers get `following`
  notifications for public replies and status changes (not their own). Audited.
- **Email transcript.** `POST /tickets/{id}/transcript` `{to?}` (202): the public
  conversation (customer, agent and AI messages; never notes, system lines or side
  conversations) emailed from the default support address to the customer or `to`. Needs
  `send_transcript` and the right to change the ticket. 409 without a support address or
  public messages; 422 for a chat/demo customer or a support address; 10 an hour per
  person, 100 per workspace (429). A line on the ticket; the audit entry holds no text.

## 2026-11-20: Translate: an order number or a single word isn't "not translated"

No route or field changed. Found retesting against the now-fixed Cevanos: "ORD-1042" to
Hindi rightly comes back as it was, but Cevanos labels it English, which the rule below
read as a failed translation (503 "Cevanos didn't translate this."). A text of fewer than
two words (an order number, a code, a single name) sent back as it was now gets the note
"Cevanos found nothing to translate in this text." instead.

## 2026-11-19: AI improve and translate say when Cevanos changed nothing

Additive: one new field on each answer. No migration. Found testing the AI features
against the real Cevanos: every translation came back untranslated but was shown as
"Translated from hi by AI", and "Shorter" never changed a reply, with no word to the
agent. The fix itself is Cevanos's (reported to them); this stops CeDesk misleading the
agent meanwhile.

- **`POST /assist/improve`** answers `{text, note}`. `note` is null, or "No changes
  suggested. Try another tone." when Cevanos sent the text back as it was (spaces
  aside). Show it.
- **`POST /assist/translate`** answers `{text, from, note}`:
  - Cevanos found another language but sent the text back untranslated: **503**
    "Cevanos didn't translate this. Try again later." (was a 200 with the same text);
  - the text is already in `to` (`from` and `to` are the same language, `en` = `en-GB`):
    200 with `note` "This is already in English." (or "…in that language.");
  - Cevanos found no language (e.g. "ORD-1042"): 200 with `note` "Cevanos found
    nothing to translate in this text.";
  - with a `note`, show it instead of "Translated from …".

## 2026-11-19: Assignee pickers can tell who takes tickets; the refusal says who and why

Additive: two new fields. No migration. Found on staging: the New ticket form's Assignee
list offered a light agent and a deactivated member, and choosing either failed with
"That person can't be assigned tickets." (the form showed nothing).

- **New on `GET /agents`** (and `PUT /me/status`, `PATCH /agents/{id}/routing`):
  - `assignable` (bool): can be given tickets: active, and the role replies to customers
    (not a light agent, nor a custom role without the reply right). List only these in
    an Assignee picker.
  - `works_on_team_id` (uuid or null): a custom role limited to one team; only that
    team's tickets can be given to them. null: any team.
- **Clearer 422** when a ticket is given to someone who can't take it
  (`POST /tickets`, `PATCH /tickets/{id}`, `POST /tickets/{id}/accept`):
  - "Meena can't be assigned tickets: the Light agent role doesn't reply to customers."
  - "Test Intern is deactivated, so can't be assigned tickets."
  - "That person isn't a member of this workspace." (an unknown id)

  The team case is unchanged ("Ravi's role works on Shipping's tickets only, …").

## 2026-11-19: Calendly: a booking link is taken as the Admin copies it

No route or field changed. No migration. Found testing the Calendly app with a real
Calendly account.

- **Fixed:** `PUT /apps/calendly` refused the link as the browser's address bar shows it
  once the page has loaded (`https://calendly.com/acme/30min?month=2026-11`), with
  `www.`, or without `https://`, and Calendly's one-off links
  (`https://calendly.com/d/<code>/<event>`). These are now accepted and saved as
  `https://calendly.com/<path>`: the query, a `#...` and a trailing slash are dropped, so
  `/book` only ever carries the page.
- Still a 422: http, another host (`calendly.com.evil.com`), a user or a port, a path
  longer than `<you>/<event>`. The message now says where to get the link: "Give your
  Calendly booking link: on Calendly, use the event's Copy link, e.g.
  https://calendly.com/acme/30min."

## 2026-11-19: Slack: alerts say why a webhook stopped working; side conversation replies read better

No route or field changed. No migration. Found testing both Slack apps against a real
Slack workspace. The Slack side conversations app now needs the `files:read` bot scope
(see below; without it everything works, a file's name just may read "[file]").

- **Slack side conversations, replies read better** (a reply's `body` in
  `GET /tickets/{id}/side-conversations`):
  - **A pasted link showed twice.** Slack labels it with the address minus `https://`, and
    it read "example.com/logs (https://example.com/logs)". Now it's just the address. A
    real label still reads "label (address)".
  - **Mentioned colleagues get their names:** `@Meena`, was `@U07ABC123`. Only the
    replier's name was asked for before. Up to 5 people per reply, asked together within
    the same 1.5 s.
  - **A shared file without its name in Slack's event** (`file_access: check_file_info`)
    read "[file: unnamed]". Its name is now asked for with `files.info`, so the Slack app
    needs the **`files:read`** bot scope; the file itself is still never fetched. Without
    the scope, or if Slack doesn't answer in time, the line is "[file]".
  - A reply that is only a file, sent without `text` and without a subtype (Slack's
    current form), is kept.
- **Slack side conversations, clearer channel errors** (422 on
  `POST /tickets/{id}/side-conversations/slack`): `channel_not_found` adds "If it's a
  private channel, invite the bot there first: type /invite @<your bot> in it." (a
  private channel the bot isn't in answers the same). An archived channel says so.
- The Slack app's setup text (`GET /apps`, `credential_help`) lists `files:read`.
- **Slack alerts, clearer messages** when Slack refuses the webhook. They show in a
  failed event's `last_error` (`GET /outbox/failed`, Settings > Channels > Failed events),
  and as the 422 when installing with such a webhook (`PUT /apps/slack_alerts`). Both used
  to say only "Slack has no such thing.":
  - 404 (removed in Slack, the Slack app uninstalled, or the channel deleted): "Slack no
    longer has this webhook: ... Add a new webhook in Slack (Incoming Webhooks) and
    install Slack alerts with its URL.";
  - 410 (channel archived): "The webhook's Slack channel is archived. ...";
  - 401/403 (revoked, or the channel doesn't let apps post): "Slack refused this
    webhook: ...".

  Timeouts and 5xx keep the general message and are retried as before.

## 2026-11-19: Jira: a clickable link back to the ticket, and clear "not found" messages

No route or field changed. No migration. Found testing the Jira app against a real Jira
Cloud site.

- **Fixed:** the description of an issue made from a ticket ends with "From CeDesk ticket
  T-1042: <link>", but the link was plain text in Jira (Jira doesn't turn text into
  links), so it had to be copied. Every http(s) address in the description is now sent
  as a link (Atlassian Document Format link marks), the ticket's and any the agent
  wrote; punctuation right after an address stays text.
- **Clearer messages** (422) where Jira answers 404:
  - `POST /tickets/{id}/jira/link` with a key Jira doesn't have: "Jira has no issue
    KAN-777, or the Jira account in Settings > Apps can't see it." (was "Jira has no such
    thing.");
  - installing Jira with a project it doesn't have: "Jira has no project NOPE, or this
    account can't see it."; with a site that doesn't exist: "There's no Jira site at
    acme.atlassian.net. Check the site name."
- Other apps' 404 now says "<App> couldn't find what was asked for (404)." instead of
  "<App> has no such thing."

## 2026-11-18: Self-service sign-up (create a workspace from the sign-in page)

All additive; nothing existing changed. Migration 0060 adds two tables. Off unless
`CEDESK_SIGNUP_ENABLED=true`: then these routes answer 404, except the config route.

- **`GET /auth/signup-config`** (no sign-in): `{enabled, captcha_site_key}`. Show the
  "Create a workspace" link only when `enabled`; `captcha_site_key` is the Cloudflare
  Turnstile key to show, or null for no CAPTCHA.
- **`POST /auth/signup`** `{workspace, workspace_name, name, email, password,
  captcha_token}`: 202 `{signup_id, code_expires_at, resend_after}`. Nothing is created
  yet: a 6-digit code (10 minutes, 5 tries) is emailed. 409 `slug_taken`, 422 (an address
  that is reserved or not 3-40 lowercase letters, digits and single dashes; a bad email;
  a password under 10 characters; a name or workspace name with a line break, a hidden
  character, or a web or email address in it), 403 `captcha_failed`, 429 (5 sign-ups an hour per IP,
  3 code emails an hour per email from one IP, 10 per email in all). A new sign-up for an
  email from the same IP replaces its waiting one; one from another IP doesn't.
  The code email holds only the code and CeDesk's own words: nothing typed on the form
  (it can name anyone's email) goes into it.
- **`POST /auth/signup/verify`** `{signup_id, code, workspace?}`: 200 `{workspace}`, then
  sign in as usual. Creates the workspace, its first Admin, the default teams and ticket
  types, the cloud plan (`CEDESK_SIGNUP_DEFAULT_PLAN`, cloud edition only) and the first
  audit entries ("Self-service sign-up", area `workspace`). Safe to repeat: the same code
  answers the same. 422 `bad_code`, 410 `code_expired` (resend) or `signup_expired`
  (start over), 409 `slug_taken` (send the same code again with a new `workspace`), 429
  (3 workspaces a day per IP).
- **`POST /auth/signup/resend`** `{signup_id}`: 202 as above; the old code stops working,
  and its email is not sent if it hadn't gone yet.
  429 before `resend_after` (60 s), or after 3 code emails an hour from this IP (10 per
  email in all).
- **Audit**: a new area `workspace`.

## 2026-11-18: Limiting the portal to some domains signs the others out

No route or field changed. No migration.

- **Fixed (S7):** when an Admin saved a domain list (`PUT /portal-settings`,
  `allowed_domains`), only new sign-ins were refused: a customer already signed in with
  another email kept using the portal until their session ended (found in the Phase 3
  retest). Now saving the list ends those sessions at once. Their next portal request
  answers 401 and their live stream ends (`signed_out`); they can't sign in again. Opening
  the list later doesn't bring an ended session back. The audit entry for the change says
  how many sessions ended (`portal_sessions_ended`).
- Every portal request also checks the email against the list, so a session made at the
  very moment the list was saved is refused on its next request: 401 with the list's
  message, e.g. "Only acme.com emails can open tickets here."

## 2026-11-18: App install forms with labels, webhook retry while off, portal names

All additive; no field was removed or renamed. No migration. Found in the Phase 3 retest
of the portal and Settings > Developers on the test server.

- **New `fields` on `GET /apps` (and every app answer).** The install form, in order:
  `{key, label, hint, send_as, secret}` for every setting and credential, e.g. Jira:
  "Jira site" (hint "acme for acme.atlassian.net."), "Atlassian account email", "Project
  key", "API token". `send_as` is `settings` (send as `settings[key]`), `secret` or
  `signing_secret` (that field of the install body); `secret` true means a password box.
  Before, only the bare keys came (`settings_fields: ["site", "email", "project"]`), so
  the Jira and Calendly boxes showed no label. `settings_fields`, `credential` and
  `second_credential` stay and say the same.
- **`POST /webhooks/deliveries/{id}/retry` answers 409** "The webhook is turned off. Turn
  it on, then send this again." when the delivery's webhook is turned off. Before, it
  answered 204 and queued the delivery, which the worker then refused ("The webhook is
  turned off."), so the page said "sent again" for something never sent. Nothing is
  queued now; once the webhook is on, the retry works as before.
- **A new customer's name** (portal sign-in, and a web form sent without a name) is made
  from the part of the email before the @: `priya.shah@` is "Priya Shah", `ravi_k+orders@`
  is "Ravi K". Before it was the bare "priya.shah", so a reply's
  `{{customer.first_name}}` said "Hi priya.shah". A known customer keeps their name.
- Tests: the DB tests connect to `127.0.0.1:5447` by default instead of `localhost`.
  Compose publishes the port on 127.0.0.1 only, and on Windows `localhost` tries IPv6
  first, so every connection waited about 2 s. `CEDESK_TEST_OWNER_URL` and
  `CEDESK_TEST_APP_URL` still override it.

## 2026-11-18: Imported help center articles are Markdown

No route or field changed. No migration.

- **Fixed (P6):** an article imported from **Zendesk or Intercom** kept the source's HTML,
  so the help center (which shows `body` as Markdown, without raw HTML) showed tags such
  as `<p class="no-margin">` and `<h2>` as text. Every article import now writes the body
  as Markdown: headings, paragraphs, line breaks, lists (nested too), bold, italics, links,
  images, quotes, code and rules keep their shape; a table becomes one line per row, cells
  split by ` | `; an embedded video becomes a link. Scripts and styles are dropped, and so
  is any other tag (its text stays). Only http(s) and mailto links and http(s) images are
  kept; a relative link keeps its text. Text is escaped so it reads as written
  (`order_id` stays `order_id`).
- **Freshdesk, Zoho Desk and Help Scout** articles, which were turned into plain text, now
  keep their formatting the same way (Freshdesk reads `description`, and
  `description_text` only when there is no HTML).
- **Articles imported before this:** re-importing doesn't change an article that is
  already here, so run **`cedesk articles-markdown`** once on each server. It rewrites
  imported articles whose body still holds HTML tags and leaves everything else alone: an
  Admin's own articles and bodies that are already text or Markdown. Each article keeps
  its dates and who last edited it. It prints how many it changed, and is safe to run
  again.

## 2026-11-17: Imports: the run report, new credentials, and what imports now keep

All additive; no field was removed or renamed. Migrations 0057, 0058, 0059.

**Run report (P0-3, P0-6).** `GET /imports/runs/{id}` (and every run in lists) gains:

- `outcome`: `in_progress`, `complete` (nothing left out, cut, linked or noted),
  `complete_with_exceptions` (it ended, but the report lists something) or `failed`.
  A run never says `complete` over incomplete data.
- `report`: `open_failures` (see `GET /imports/runs/{id}/failures`); `losses`, a list of
  `{key, count, meaning}` (for example `files_linked`, `file_gone`, `file_placeholder`,
  `history_capped`, `body_as_file`, `tags_over_limit`, `date_replaced`, `archive_capped`,
  `article_cut`); `warnings`, what the source can't give, said before the run **or found
  during it** (each line once); `reconciliation` per kind: `{in_source, accounted_for,
  difference}`.

**New `POST /imports/connections/{id}/credentials`** (Admin, 200, returns the connection).
For an import that stopped because the source refused the key (a revoked key, an expired
token): body `{"credentials": {...}}`, the same keys as when connecting. The new credentials
are checked with the source and must reach **the same account** (409 "another account"
otherwise); they replace the old ones, then `POST /imports/runs/{id}/resume` carries on.
422 when the source refuses them, 409 when the connection was closed or is a CSV file, 503
when the source can't be reached. The history records `credentials_updated` and the audit
log an entry; neither holds the credentials.

**Resume** (`POST /imports/runs/{id}/resume`) of a CSV run is now refused (409 "no longer
stored") when storage no longer has the file, instead of queuing a run that fails at once.

**Sync (P1-10).** A sync look no longer undoes a CeDesk edit: status, priority, owner, team,
tags, subject and fields change only where the source changed them since the last look;
the ticket's system line says what changed ("Updated from Zendesk: ..."), and "(replacing a
CeDesk change)" when it overwrote an edit made in CeDesk. A tag removed in the source is
removed in CeDesk; an owner removed in the source is unassigned.

**Tickets and contacts.**

- `GET /tickets/{id}` `contact` gains `phone` and `organization` (from an import, when the
  source had them; null otherwise). An import fills them only where blank; erasure clears
  them.
- Messages gain `recipients` (`{to, cc, bcc}`, imported messages only): who the old help
  desk says the message went to. Never used for replies (`email` is unchanged).
- Imported tickets carry more `fields`, the source's own data CeDesk has no column for:
  `source_type`, `source_url`, `more_tags` (tags past 20), `source_cc`,
  `source_followers`, `source_links` (e.g. `related 123; parent 456`), `source_sla_due_at`,
  `source_sla_breached`. A link to a ticket already imported is also a CeDesk link.
- Imported articles keep the source's published and updated dates; a translation is its own
  article titled with its locale, e.g. "Refunds (fr)".
- **Portal fix (imported tickets only):** on an imported ticket the customer now sees only
  the fields of the ticket's type. Before, `GET /portal/tickets/{id}` and the list showed
  every field an import brought (the old desk's custom fields, `source_url`, `source_cc`,
  ...). Tickets not imported show their fields exactly as before.
- **Erasure:** erasing a contact now also removes their address from `source_cc` and
  `source_followers` on other customers' imported tickets and from imported messages'
  `recipients` (the other addresses stay; the erase response counts
  `imported_addresses` and `imported_recipients`). The privacy export includes `phone` and
  `organization`.

**Connect (`POST /imports/connections`).**

| source | change |
|---|---|
| `zendesk` | credentials: `client_id` + `client_secret` (an OAuth client, recommended), or `access_token`, or `email` + `token` (API token; Zendesk retires these 30 Apr 2027) |
| `freshdesk` | archived tickets are now imported **by default**; `include_archived`: `"false"` turns it off |
| `zoho` | `include_archived`: `"true"` imports archived tickets (needs the `Desk.search.READ` scope; at most 5,000 per department) |
| `hubspot` | `token`: a private app's access token or a service key; optional scopes add calls, meetings and inbox threads |

`credentials_hint` comes from `client_id` or `access_token` when those are used, never from
a secret.

## 2026-11-17: Imports: resume a failed import where it stopped

- New `POST /imports/runs/{run_id}/resume` (Admin, 202, returns the run): queues a `failed`
  run again; the worker carries on from its last saved page (the failed page is read again,
  the ones before it are not). The same run keeps its id, counts, options, team mapping, sync
  setting, start time and failures; `retry_attempts` starts from 0 and `last_error` is
  cleared. 409 when the run isn't failed (in progress, finished or syncing), when its
  connection was closed or its stored credentials can't be read, or when another run of the
  connection is in progress or syncing; nothing changes then. 404 for an unknown run (or one
  in another workspace). Two resumes at once queue it once; accepts `Idempotency-Key`.
- The import history records a `resumed` event (who, and where it carries on from: kinds
  done, whether a page was saved, what was made so far, why it had stopped; never the
  source's raw cursor). The audit log has a `resumed` entry under imports.
- Starting a run, resuming one and closing a connection now take turns on the connection,
  so they can't interleave. Existing responses are unchanged.
- Fix: `POST /imports/runs/{id}/sync-stop` no longer clears the run's lease. Stopping the
  sync while the first import (or a sync look) was running let a second worker take the same
  run. And a stop at the very moment the import ended could leave the run finished, not
  syncing, but with its credentials kept; the stop now waits for the worker and deletes them.
  Responses are unchanged (200 with the run; 409 when the run isn't syncing).
- Workers: each run now carries a lease token (migration 0056). A worker that stalled
  past its lease, after another worker took the run, can no longer save a page, move the
  cursor, pause, retry, fail or finish the run; its page is rolled back and its copied files
  deleted. No API change.

## 2026-11-17: Imports: one record that can't be read never stops a run; retries end (P0-2)

- New `GET /imports/runs/{run_id}/failures` (Admin, cursor pages, last failed first): the
  records a run left out because the source could not give them, each with `kind`,
  `external_id`, `category` (`not_found`: deleted in the source after it was listed;
  `temporary`: it kept failing after every retry; `incomplete`: imported without all its
  history), `attempts`, `last_error` (our words, never a credential or customer text),
  `first_failed_at`, `last_failed_at`, `status` (`open`; `resolved`: read in full later;
  `dismissed`: an Admin accepted the loss), `resolved_at` and `resolved_by_id`. They stay after
  the run ends. A failure is resolved only when the record is read in full again, never just
  because the ticket exists.
- New `POST /imports/runs/{run_id}/failures/{failure_id}/dismiss` (Admin): ends an open
  failure as `dismissed`, recording who decided. 409 when it is not open; 404 when unknown.
- Run objects (`GET /imports/runs/{id}` and the other routes that return a run) carry
  `retry_attempts`: failed tries of the page the run is on. `counts.<kind>.failed` counts the
  records left out and `counts.<kind>.incomplete` those imported without all their history.
  New fields; nothing else changes.
- Behaviour: a ticket deleted after it was listed no longer fails the import (Freshdesk, Help
  Scout, Zoho, Gorgias; an Intercom conversation is now noted instead of dropped silently). A
  Zendesk ticket whose comments answer 404 is still imported with its description, but is now
  listed as `incomplete` instead of passing as complete (likewise a Zoho thread gone mid-read).
  A temporary error is retried with backoff for a bounded number of tries (settings
  `import_retry_*`); after that the failing record is set aside, or, if the page itself can't
  be read, the run fails with a message that says so. Refused credentials still stop a run.

## 2026-11-17: The ticket list shows each ticket's Jira issues (Phase 3, T10)

- `GET /tickets` rows (and `GET /tickets/{id}`) carry `jira_keys`: the keys of the Jira
  issues linked to the ticket (`["SUP-7", "SUP-12"]`), by key, or `[]`. It is read in the
  same query as the row, so the list makes one call. A new field; nothing else changes.
## 2026-11-16: UI test fixes: a bell on manual assign, a VIP line, the customer's rating, the Cevanos events

- Assigning a ticket to someone else by hand (`PATCH /tickets/{id}` with `assignee_id`, or
  `POST /tickets` with one) now sends them an `assigned` notification ("<who> assigned you
  T-123: subject"). Taking a ticket yourself, unassigning, and an unchanged assignee send
  nothing. Auto-assignment keeps its own text.
- Turning a customer's VIP flag on or off (`PATCH /contacts/{id}/profile`) now writes a system
  line ("Customer marked VIP by <who>", "VIP removed by <who>") on each of the customer's open
  tickets, the same set the SLA refresh walks. Resolved tickets and other customers get none.
- `GET /contacts/{id}/tickets` and `PATCH /contacts/{id}/profile`: `contact` now has
  `csat_average` (1-5, null: none yet) and `csat_count`, the same two fields the ticket's
  customer card already had.
- `GET/PUT /cevanos/connection`: new `webhook_events`, the four events (`conversation.escalated`,
  `.classified`, `.reopened`, `.closed`) to subscribe the Cevanos webhook to. `webhook_path`
  is unchanged.

## 2026-11-16: Imports: the dry run says when "to create" is only a guess (Phase 2, M4)

- `POST /imports/connections/{id}/dry-run`: `will_create` is the source's total minus what
  this help desk brought before (totals, not ids). When something from it is here already,
  `warnings` now says the count is a guess, and when more is here than the account has
  (another account of the same help desk, or deleted there) it says why the count shows 0.
  The run itself checks each one by its id. No field changes.

## 2026-11-16: Imports: an import run again updates tickets, and sync brings owner, team and tags (Phase 2, M9)

- An import run again on an account already imported no longer only skips the tickets that
  are here: each one gets its new messages, status, owner, team and new tags, the same as a
  sync look. In `counts.tickets`, such a ticket counts as `updated`; one with nothing new
  stays `skipped`.
- A sync look (and a re-import) now also sets the ticket's assignee when the source's
  assignee is an active CeDesk member (matched by email), its team when the source's group is
  mapped in `team_map`, and adds the source's new tags. An owner the source doesn't name, or
  names but CeDesk doesn't know, is left as it is; tags are never removed. Each such change
  adds a system line "Updated from <source>: ...". No route or field changes.

## 2026-11-16: Outbound calls: IPv4 first, and the next address when one can't be reached

Imports, webhooks and apps connect through the pinned transport. It used the first checked
address, and IPv6 addresses sort first, so from a server or container with no IPv6 route a
host with both (e.g. Intercom's `intercom-attachments-*.com`, where email files live) failed
with "can't be reached: ConnectError" and the run retried forever. It now tries IPv4
addresses first, then the next checked address when one can't be connected to (still only
addresses that passed the public check). No route or field changes.
## 2026-11-16: Cevanos AI features, orders from Cevanos, Governance holds, retention export (Phase 3, AI1-AI7, X7, X11, C12, O2)

Every AI feature works **only when the workspace has a Cevanos connection** (the gate is
the connection, not `CEDESK_EDITION`; CeDesk itself has no AI). The Cevanos routes these
call are in `docs/api/CEVANOS_V1_FOR_CEDESK.md`.

- `GET /me` has `ai`: true with a Cevanos connection. Show the AI buttons and the AI card
  only then.
- Without a connection every AI route answers **409 `cevanos_not_connected`** ("Connect
  Cevanos in Settings to use this."). Cevanos down or slow: **503**. The workspace's key
  without the scope a route needs: **409 `cevanos_scope_missing`**, naming the scope.
  Cevanos refusing the key: 409 `cevanos_refused`. Errors may now carry such a code
  instead of the class name.
- Nothing an AI answer says is stored or audited; card numbers are taken out of every
  text before it leaves CeDesk. API keys can't use the AI help (403: it spends the
  Cevanos workspace's AI credits).
- `POST /tickets/{id}/summary` -> `{summary}` (AI1, X11): the conversation, internal notes
  too (it is for agents), never system lines. Right to read the ticket; team scope.
- `POST /tickets/{id}/draft` -> `{text}` (AI4): a suggested reply for the reply box, never
  sent by itself. Written without internal notes, by the chat's Cevanos AI agent for a
  ticket from a Cevanos chat. Needs `reply` (light agents: 403).
- `POST /assist/improve {text, tone?}` -> `{text}` (AI2). `tone`: professional (default),
  friendly, empathetic, concise. At most 8000 characters.
- `POST /assist/translate {text, to}` -> `{text, from}` (AI3). `to` is a language code
  (en, hi, pt-BR); `from` is what Cevanos found. A ticket's `language` (triage) says what
  the customer writes in.
- `GET /reports/ai?from&to` -> `{from, to, ai: {conversations, handed_over,
  handover_rate, ai_resolved, ai_resolved_rate, ai_csat, ai_csat_responses}}` (AI7):
  rates 0-1, CSAT 1-5, null when there is nothing to count. Needs `reports`; the period
  as the other reports (default the last 30 days).
- `POST /cevanos/connection/check` also lists the AI scopes a key lacks (`ai:assist`,
  `contacts:read`, `analytics:read`) in `missing_scopes`; `ok` stays true (handovers work).
- **Sidebar orders and payments from Cevanos** (AI5, C12): with a connection,
  `GET /tickets/{id}/orders` and `/payments` read from the stores connected in Cevanos
  (`source: "cevanos"`), for the chat's contact (a ticket from a Cevanos chat) or the
  customer's email. A store Cevanos couldn't read is named in `message`
  ("Not read from woocommerce just now."); Cevanos down, a missing `contacts:read` or an
  unknown customer makes the card `available: false` with the reason, never the ticket.
  `PaymentOut.url` may now be null.
- **The chat's real customer** (AI6): after a handover (or a convert) is saved, CeDesk asks
  Cevanos who the chat's customer is. Their email already a customer here: the ticket
  joins them (their name kept) and the "Chat customer" placeholder is deleted. Else the
  placeholder takes the real name and email. Best effort: anything failing keeps the
  placeholder.
- **Governance holds** (X7): a `conversation.escalated` webhook may carry
  `data.hold {id, action, amount?, currency?}` when Cevanos's AI handed over because
  Governance holds an action. It becomes an approval request on the ticket ("Refund
  499.00 INR (Cevanos Governance hold)"), once per hold; a bad hold refuses the webhook
  (422). `ApprovalOut` has `cevanos_hold_id`; for a hold `requester_*` and `approver_*`
  are null: anyone with `approve` who sees the ticket decides it, and it is in their
  `GET /approvals/waiting`. The decision goes to Cevanos by the worker (retried, with an
  Idempotency-Key); the ticket says when Cevanos was told, or why not.
- **Export before retention deletes** (O2): `PUT /retention` takes
  `export_before_delete` (left out or null: unchanged; `GET /retention` shows it). When
  on, each batch retention deletes (live and archived tickets) is first written to a
  JSON file: the privacy export's ticket shape with each ticket's `customer`. Kept 30
  days. `GET /retention/exports` (Admin) lists them; `GET /retention/exports/{id}/file`
  downloads one (audited, area `retention`, action `downloaded`). Erasing a customer
  deletes every export holding their tickets (erase `counts.retention_exports`). With the
  switch on and no storage, or a file that can't be written, nothing is deleted. The
  run's audit detail gets `exports`.

Migration 0053 (after 0052): `hd_approval.cevanos_hold_id` (requester and approver
nullable for holds only), outbox event `approval.decided`,
`hd_retention.export_before_delete`, `hd_retention_export`. Downgrade refuses while hold
approvals or retention exports exist.

## 2026-11-16: Imports: a sync counts a status-only change as updated (Phase 2, M9)

`GET /imports/runs/{id}`: in `counts.sync`, `updated` now also counts a ticket whose status,
priority or resolved time changed in the source with no new message. Before, only tickets
with new messages were counted (the change itself was always saved). A look that finds
nothing really changed adds nothing. No route or field changes.

## 2026-11-16: Archived ticket page: the type and the rest of its history (Phase 3, O3)

`GET /archive/tickets/{id}` now returns everything the archive keeps, typed:

- `type_name`: the ticket type as it was when archived (the type may be gone).
- `related`: one list per kind, oldest first, named as on a live ticket so the same
  components show both:
  - `time_log` (minutes, billable, note, member_name, logged_at)
  - `tasks` (text, owner_name, due_at, done_at, created_at)
  - `approvals` (what, amount, currency, state, decision_note, requester_name,
    approver_name, decided_by_name, decided_at, created_at)
  - `links` (the other ticket's `ticket_id`, `number`, `label`; kind, created_at)
  - `side_conversations` (subject, via, `to`, from_address, created_at,
    last_message_at, and `messages`: direction, author_name, from_address, body,
    created_at)
  - `jira_issues` (`key`, url, made_here, created_at)
  - `emails` sent from it (from_address, to_addresses, cc_addresses, subject,
    body_text, `sensitive`, status, sent_at, created_at)
  - `cevanos_chat`: for a handover, the Cevanos chat it came from (conversation_id,
    agent_id, channel_kind, `handover`: the handover card, taken_over_at, closed_at,
    created_at); else null. Its messages are the ticket's messages. Never its polling
    state.
- An email that carried a secret (a reset link) has `sensitive: true` and `body_text`
  null: it is archived without its body, and never shown even if one were kept.
- Tickets archived before migration 0052 have empty lists and a null `cevanos_chat`.
- Same rights and team scope as before: a team-only role gets 404 for another team's.

Changed from the first version on `main` (2026-11-16, never used by the frontend): the
lists were at the top level as untyped objects; they are now under `related`, and
`side_conversations[].to_addresses` is `to` and `jira_issues[].issue_key` is `key`, as on
live tickets. No migration.

## 2026-11-13: Mobile agent app: queue and one-tap reply (Phase 3, P8)

Two routes for the mobile app. Everything else on a phone (the ticket screen, notes, status,
notifications) uses the ordinary routes. Same rights and team scope as the web app.

- `GET /me/queue?limit=` (1-100, default 50): tickets not resolved and not merged that are
  yours or nobody's. Yours first, then chats waiting to be accepted, then by SLA time left,
  then oldest. Each has `mine`, `waiting_to_accept`, the contact's name and the last message
  a customer can see (`last_kind` customer, agent or ai; first 140 characters; never a
  note). A `team_only` role sees its team's only.
- `POST /tickets/{id}/mobile-reply` `{"body"}` -> 201 `{message, saved_as, accepted}`. On a
  chat handover nobody has accepted, the reply accepts it first (line "Neha joined the
  chat (mobile)", so the customer hears a person joined). `accepted` is the ticket's state
  after the call (true once accepted, by this reply or before), so a replay or a second tap
  answers the same as the first. A second tap that finds the chat just accepted by the first
  replies all the same (no 409). If the reply fails after the accept, the accept stands and
  the error message says so; send the reply again. A light agent can't reply: the text is
  saved as a private note, `saved_as` is `note` and a waiting chat stays waiting.
  `Idempotency-Key` is honoured, so a double tap with one key sends once. 403 on another
  team's ticket (view only), 404 on an unknown one.

Push notifications to phones came with this release: see "Push notifications to the mobile
app" below.
## 2026-11-13: Demo and sample tickets (Phase 3, D1-D3)

Three routes for sales demos and for trying CeDesk out. Admin only (a custom role with
`settings` is not enough), audited (area `demo`), and off unless the server turns them on
with the new setting `CEDESK_DEMO_ENABLED=true` (default false). 403 "Demo data is off on
this server..." when it is not set, and 403 "Demo data is never on a production server
(CEDESK_ENV=production)." on production even when it is. Each answers
`{"created", "deleted"}`.

- `POST /demo/seed` -> 201: 16 tickets. The 6 samples; 5 past tickets resolved over the
  last week, each with a CSAT rating and a first reply and resolution that took hours; 4
  live tickets assigned to you (a reply, a note, a task, time logged, one Pending); and 1
  chat handover waiting to be accepted. 409 "Demo data is already there; use reset." when
  demo tickets are already there.
- `POST /demo/samples` -> 201: "Load sample tickets", the 6 samples only (new, from
  customers on email, chat and the web). 409 when the samples are already there.
- `POST /demo/reset` -> 200: loads the demo again, then deletes the old demo tickets
  (with their messages, notes, tasks, time, approvals, ratings and files) and the demo
  customers left with no ticket. Only demo data is touched: tickets made by hand,
  imported or from a channel stay, and so do members and settings. If a step fails, what
  was made is deleted again and the old demo stays as it was. Audited once, as `reset`
  with `{"deleted", "created"}`. Other workspaces are never touched.

Only one demo call runs at a time per workspace (a second one waits, then gets its 409).
Customers write in through a channel, so the rules, triage, routing and SLA run on every
ticket (the "refund" sample goes to Billing at High with the default rules). Demo tickets
have `source: "demo"`, and nothing about them leaves CeDesk: no webhook deliveries, no
Slack alerts, no CSAT survey, and agent replies to them are not emailed. The demo
customers have `.invalid` addresses, which are never delivered to. The seed stores no
files. Demo ratings show `source: "portal"` (the rating's ticket is the demo one).
`cedesk seed-demo` still makes a whole demo workspace with members.
## 2026-11-13: Push notifications to the mobile app (Phase 3, P8)

Banners on agents' phones, through Firebase Cloud Messaging (it reaches iPhones too, with
the app's Apple key uploaded to Firebase).

- `POST /me/devices {"platform": "ios"|"android", "token"}` -> 201: after sign-in, with
  the app's FCM registration token; the phone is tied to this sign-in. The same token
  again refreshes it (under your current sign-in). A token registered to someone else
  who is still signed in on it -> 409; once their sign-in has ended it moves to you. Not
  with an API key (403). You keep your 10 newest phones.
- `GET /me/devices` -> `{"push_on", "devices": [{id, platform, token_hint, created_at,
  last_seen_at}]}`: your phones, never the token itself (`token_hint` is its last 6
  characters). `push_on: true` only when both Firebase settings are set.
- `DELETE /me/devices/{id}` -> 204. Someone else's device: 404. Ending a sign-in removes
  its phones anyway: sign-out, a password change (your other sign-ins), an Admin's
  password reset, deactivation; a phone whose sign-in expired gets nothing.
- Banners for four notifications: a ticket assigned to you ("New ticket for you"), a
  mention ("You were mentioned"), a customer reply ("The customer replied") and a
  Cevanos chat waiting for Accept ("A chat is waiting for you": new notification kind
  `handover`, to the assignee, else the team's Available agents; for such a chat the
  "assigned" one gets no banner, and none once it is accepted). The body
  is the ticket's number (`T-1042`), never its subject or a message; `data` has
  `ticket_id`, `notification_id` and `kind` so the app can open the ticket. Everything
  else stays in the bell.
- The worker sends them after the emails: claimed with SKIP LOCKED under a lease (other
  workers skip them), 10 at a time, at most 20 s a pass (the rest wait for the next),
  5 s a request. One older than 10 minutes is dropped (it is in the bell). A network
  error or a busy Firebase (429, 5xx) is retried a minute later, at most 5 tries. A
  token Firebase says is gone (UNREGISTERED, NOT_FOUND, 404) is deleted; INVALID_ARGUMENT
  keeps the device. A refused key stops sending for that pass (logged once) and the
  banners wait. A deactivated member gets none.
- Settings (worker): `CEDESK_PUSH_FCM_PROJECT_ID` and `CEDESK_PUSH_FCM_SERVICE_ACCOUNT`
  (the service account key's JSON). Both empty: push is off and nothing else changes.
  One without the other, or a key that can't be read, stops the worker with the reason.
  Tokens and the key are never logged; the database engine hides statement values from
  logs and errors (`hide_parameters`).

Migration 0051 (after 0050): `hd_push_device` (with the registering `session_id`), and on
`hd_notification` `push_handled_at`, `push_claimed_until`, `push_attempts` and kind
`handover`.

## 2026-11-13: Calendly app and the saved reply /book (Phase 3, PL7, W19)

- New app `calendly` in `GET /apps`: `card: "book"`, `settings_fields: ["link"]`,
  `credential: null` (a booking link is public, so nothing secret is kept).
- `PUT /apps/calendly {"settings": {"link": "https://calendly.com/acme/30min"}}`: only
  `https://calendly.com/<you>` or `https://calendly.com/<you>/<event>`; a credential or
  any other setting is a 422. Installing adds the saved reply `/book` ("Hi
  {{customer.first_name}}, you can pick a time that suits you here: <link>", `source:
  calendly`); when the workspace already has its own `/book`, Calendly's is `/book1`.
  Audited (area `apps`, with `saved_reply`; and area `saved_replies` whenever Calendly
  adds, changes or deletes the reply).
- Changing the link: if `/book` is still Calendly's text, or the Admin's text still has
  the old link, only the link is swapped for the new one. If the Admin edited it beyond
  that (the old link is gone), it is left unchanged and the answer's new field
  `AppOut.note` says "/book was edited by hand; update its link yourself." (also in the
  audit entry). `note` is null otherwise, and always null in `GET /apps`.
- If the Admin deleted `/book` by hand, saving Calendly's settings again adds it back
  (with the current link). Renaming it keeps it Calendly's (relinked under its new name).
- `DELETE /apps/calendly` deletes Calendly's reply only if its text is exactly what
  Calendly wrote (a rename alone doesn't count as an edit); an edited one is kept and
  becomes an ordinary reply (`source: manual`), with a note in the audit
  (`saved_reply_kept`). Never touches a `/book` of your own; the apps audit lists
  `saved_replies_removed`.
- `InstallIn.secret` is now optional in the schema: every app except Calendly still
  needs it (422 "Paste the ..." without it).
- `AppOut.credential` may now be null (Calendly takes no credential): clients that
  showed a credential field for every app must hide it when it is null.

Migration 0050 (after 0049).

## 2026-11-13: Archive tier for old resolved tickets (Phase 3, O3)

Resolved tickets older than the workspace's archive age (default 120 days) move out of
the ticket list to the archive once a day, so the ticket list, views, search and reports
stay fast. They are still found by number or customer and open read only.

- `GET /archive/tickets?number=1042` (or `T-1042`), `?email=`, `?contact_id=`: at least
  one, else 422. Newest first, at most 50. Same rights as reading tickets; a team-only role
  sees its team's only.
- `GET /archive/tickets/{id}`: read only, with everything that was on the ticket: every
  message (internal notes too; `email`: an email's headers), the files' names, sizes and
  types (`files`, and per message), the tags, fields, the CSAT rating, and its history
  (time logged, tasks, approvals, links, side conversations, Jira issues, emails sent and
  the Cevanos chat: in `related` since 2026-11-16, see "Archived ticket page" above).
  `team_name` and `assignee_name` are as
  they were when it was archived (the team or member may be gone). 404 when it isn't
  archived or is another team's. An archived ticket can't be changed, replied to or
  reopened; `GET /tickets/{id}` answers 404 for it.
- `GET /archive/settings`, `PUT /archive/settings {"after_days": 30-3650 | null}`
  (null: 120). Settings right, audited (area `archive`).
- The worker moves them in batches with `FOR UPDATE SKIP LOCKED`, so several workers never
  move a ticket twice. Each run is audited (area `archive`, action `archived`). An
  imported ticket counts from when it was imported, as for retention.
- A ticket a live one still needs waits, however old: one a ticket still in the list
  names as its parent (`parent_id`) or as what it was merged into (`merged_into_id`), one
  linked to a live ticket that isn't resolved, or one with an email still waiting to be
  sent. Children and merged tickets (named by nobody) move first; the ticket they named
  moves on a later run, once they are archived. So no live ticket ever loses its parent,
  merge target or open link.
- A customer's late email answer to an archived ticket (its `In-Reply-To`/`References`, or
  `[T-1234]` in the subject from that ticket's customer) becomes a new ticket, tagged
  `archived-follow-up`, with the line "Follows archived ticket T-1234". The same email
  delivered twice is still a duplicate.
- Retention deletes from the archive too, with the files, events (`hd_outbox`) and
  webhook deliveries, as for live tickets; its audit detail gets `archived` (how many came
  from the archive).
- Privacy: a customer's export lists their archived tickets (`"archived": true`; the
  export's `counts` include them), and erasing a customer blanks those too (messages and
  their email headers, emails sent, tasks, approvals, time notes), deletes their files and
  erases their events and webhook deliveries (erase `counts` get `archived_tickets`).
- Usage: `storage_bytes` counts archived tickets' files too (until erased or deleted).
- Imports: a ticket already imported and since archived is skipped, never imported again.

What leaves with a ticket and is not kept: its notifications and mentions (agents'
inboxes) and rating links (long expired). Reports count live tickets only, so periods
older than the archive age show fewer tickets and ratings than before.

Migrations 0049 (after 0048) and 0052 (after 0051): 0052 adds the archive's `related`,
`file_bytes`, `source_id` and `email_ids` and their indexes, for servers that already ran
0049 (tickets archived before it get `source_id` and `file_bytes` from what they kept,
and an empty history). Both downgrades refuse while any ticket is archived.

## 2026-11-13: Side conversations in Slack (Phase 3, X5, the Slack part)

A side conversation can now be held in a Slack channel (#warehouse) as well as by email.
The customer never sees it, and a reply in the thread comes back to the ticket.

- New app `slack` ("Slack side conversations") in `GET /apps`, with `card: "side"` and
  `second_credential: "signing_secret"`. `PUT /apps/slack`
  `{"secret": "xoxb-...", "signing_secret": "..."}`: the bot token is checked with Slack
  (`auth.test`) and both are kept encrypted together; only the token's last 4 characters
  are shown, and neither is ever audited. `InstallIn` has a new optional
  `signing_secret` (any other app with it: 422). The Slack app needs the bot scopes
  `chat:write`, `channels:history`, `groups:history`, `users:read`, the events
  `message.channels` and `message.groups`, and the Request URL below.
- `POST /tickets/{id}/side-conversations/slack` `{"channel": "#warehouse", "body"}` ->
  201: the bot posts the agent's message in the channel with the ticket's number and
  subject (never the customer's messages). 409 without the app; 422 when the channel
  doesn't exist or the bot isn't in it; 503 when Slack doesn't answer. Same rights and
  team scope as by email.
- `POST /side-conversations/{id}/messages` on a Slack one posts in the same thread.
- `POST /slack/events/{workspace_id}`: public, for Slack's Events API. Every request must
  carry Slack's signature made with this workspace's signing secret, at most 5 minutes
  old, or it is a 401 before anything is read. It answers Slack's URL check (challenge).
  A person's reply in a side conversation's thread is saved on it (once, even if Slack
  sends it again), a line goes on the ticket ("Ravi replied in the side conversation in
  Slack #warehouse") and the assignee gets a `side_reply` notification. A bot's message,
  an edit, a delete, or any other thread is ignored. A reply with a photo or file keeps
  its text plus a `[file: name]` line per file (the file isn't downloaded). Slack's
  markup is made readable: `<@U123>` -> `@name` (or `@U123`), `<https://x|label>` ->
  `label (https://x)`, `&lt; &gt; &amp;` unescaped. The reply, the ticket's line and the
  notification are saved first, together, under "Slack user U123"; the person's name is
  then asked of Slack for at most 1.5 s and, if Slack answers in time, replaces it in the
  reply, its mentions and the ticket's line (a slow or failed lookup is not an error).
  A malformed timestamp header (e.g. `²`) or an event after the app is uninstalled is
  a 401, nothing stored.
- Side conversations have a new field `via`: `email` or `slack`. For Slack, `to` is the
  channel and `from_address` is empty.
- An email can never attach itself to a Slack thread, whatever its reply headers say.

Migration 0048. Not yet tried against a real Slack workspace: the shapes follow Slack's
API docs.

## 2026-11-13: Imports: HubSpot and Zoho Desk (Phase 2, M1)

New `source` values for `POST /imports/connections`: all 7 help desks of md M1 can now be
connected (plus a CSV file). Everything else (dry run, run, team map, files, sync, history)
works as for the other sources.

- `hubspot`: `credentials: {"token": ...}`, a private app token with the scopes `tickets`,
  `crm.objects.contacts.read`, `crm.objects.owners.read`, `sales-email-read` and `files`.
  No settings. Groups are ticket pipelines. A stage marked closed -> resolved, a "waiting on
  contact" stage -> pending, any other -> open. Emails and notes on a ticket become messages,
  their files are copied. HubSpot has no knowledge base or saved replies in its API: the dry
  run says so in `warnings`.
- `zoho`: `settings: {"region": "us"|"eu"|"in"|"au"|"jp", "org_id": optional}`,
  `credentials: {"client_id", "client_secret", "refresh_token"}` from a Zoho Self Client with
  `Desk.tickets.READ`, `Desk.contacts.READ`, `Desk.basic.READ` and `Desk.articles.READ`.
  `org_id` is needed only when the account has several organisations (the error lists them).
  Groups are departments. Status by Zoho's status type: Open -> open, On Hold -> pending,
  Closed -> resolved. Threads and comments become messages; help center articles are
  imported; Zoho's email templates are not (the dry run says so).
- Both read only (GET; the one POST is the token exchange or a HubSpot search), and only
  from their own hosts. Credentials are never shown back.

Not yet run against a real HubSpot or Zoho account: field shapes follow their API docs.

## 2026-11-12: Fixes from the review of webhooks, apps and retention (PL3-PL7, C12, O2)

- Erasing a customer (S11) now also clears their webhook deliveries: the body becomes
  `{"erased": true}`, the receiver's saved answers go, and one not sent yet is stopped
  (`failed`, "Stopped: the customer was erased."). The erase's `counts` add
  `webhook_deliveries` and `webhook_responses`.
- The webhook log keeps 30 days: delivered and failed deliveries (and their tries) older
  than that are deleted by the worker. One still being tried stays.
- Every call a workspace can point (webhooks, imports and their files, Shopify, Stripe,
  Jira, Slack) now connects to the exact address it checked (public only), with the host
  name kept for HTTPS. A host whose address changes between the check and the connection
  (DNS rebinding) can no longer reach the server's own network.
- The Shopify orders card looks the customer up first (`customers/search.json`, the exact
  email only) and reads that customer's orders; an order whose email isn't the
  customer's is never shown. Shopify's order list can't be filtered by email, so before
  this the card could show the shop's latest orders, other customers' included.
- Retention counts an imported ticket from when it was imported (the latest run of its
  import), not from its old resolved date: importing years of history no longer has it
  deleted the next day. A deleted ticket's events and webhook deliveries go with it.

## 2026-11-12: Usage, cloud plan limits and retention (Phase 3, O2, O4, O5)

- New (Settings): `GET /usage` → `{plan, agents, tickets_this_month, storage_bytes,
  limits: {agents, tickets_month, storage_bytes}, retention_days}`. Agents are active
  members who take tickets (light agents are free seats); tickets are this calendar month
  (UTC), not imported; storage is the files on tickets.
- Cloud plan limits (O4): only on the cloud edition (`CEDESK_EDITION=cloud`) and only for
  a workspace given a plan with `cedesk set-plan --workspace <slug> --plan
  free|growth|enterprise|none` (audited, area `plan`). A self-hosted install, or a
  workspace with no plan, has no limits. Over a limit, these answer 402 with a clear
  message: adding a member who takes tickets (or reactivating one, or making a light agent
  an agent), uploading a file, and an agent or API key opening a ticket. A customer's own
  email, chat, portal or inbound-API request is never refused. Plans come from
  `CEDESK_PLANS` (JSON); empty = the md D6 proposal (Free: 3 agents, 1,000 tickets a
  month, 1 GB, 1 year; Growth: 50 GB, 3 years; Enterprise: none).
- New (Settings): `GET /retention`, `PUT /retention` `{closed_ticket_days}` (30 to 3650,
  or null to keep for good; audited, area `retention`) → `{closed_ticket_days,
  plan_history_days, effective_days, ...}`. The worker deletes resolved tickets older
  than `effective_days` (the setting, capped by the plan's history), with their messages,
  files (from storage too) and the rest, once a day; each run is audited as a server
  change. Open and Pending tickets are never deleted.
- Not in this change (md cut line): the archive tier (O3) and exporting before deleting.
- Migration 0047: `hd_workspace_plan`, `hd_retention` (forced RLS).

## 2026-11-12: Side conversations by email (Phase 3, X5)

- New: `POST /tickets/{id}/side-conversations` `{to: [emails], subject?, body}` → 201: an
  email to another team or a supplier (warehouse@, the courier), from the ticket's support
  address (the one the customer wrote to, else the default). Subject: the agent's, or
  "About <ticket subject>", with the ticket's label `[T-1042]`. Needs the right to reply
  and to change the ticket (team scope); light agents can't (403). Not to the ticket's
  customer nor to one of the desk's own addresses (422); 409 without a support address,
  or with 20 already. The worker sends it with the usual retries; if it can't, the ticket
  gets a line.
- New: `POST /side-conversations/{id}/messages` `{body}` → 201: writes again, to the same
  addresses, threaded under the earlier emails (In-Reply-To, References).
- New: `GET /tickets/{id}/side-conversations` (anyone who can read the ticket): each with
  `messages` (`direction` out or in, `body`, `author_name`, `from_address`,
  `created_at`).
- Their reply: email in recognises it by its reply headers before it looks for a ticket,
  saves it on the side conversation (once, however often it arrives), writes a line on
  the ticket ("warehouse@acme.com replied in a side conversation") and tells the
  assignee (notification kind `side_reply`, new). It is never a customer message: the
  portal and the customer's emails never show any of it.
- Slack side conversations (#warehouse) need a Slack bot to bring replies back; they
  are a follow-up (md X5's other half).
- Migration 0046: `hd_side_conversation`, `hd_side_message` (forced RLS); notification
  kind `side_reply`.

## 2026-11-12: Apps: Jira issues from tickets and Slack alerts (Phase 3, X10, W20, PL7)

- `GET /apps` now also lists `jira` and `slack_alerts`; install them with `PUT /apps/{app}`
  like the others (Settings, audited, credential sealed):
  - Jira: `settings: {site: "acme", email, project: "SUP"}`, `secret`: an Atlassian API
    token. Checked with Jira (the token works and sees the project) before it is saved.
  - Slack alerts: no settings, `secret`: the Slack Incoming Webhook URL
    (`https://hooks.slack.com/services/...`). Installing posts a test line to the channel.
- New: `GET /tickets/{id}/jira` (anyone who can read the ticket); `POST /tickets/{id}/jira`
  `{summary?, description?}` → 201 `{key, url, made_here, created_at, created_by_name}`:
  an issue of type Task in the app's project, summary = the ticket's subject unless given,
  description = what the agent writes plus a link back to the ticket (never the
  customer's messages unless the agent puts them in); `POST /tickets/{id}/jira/link
  {key}` links an issue that exists (checked with Jira); `DELETE /tickets/{id}/jira/{key}`
  takes it off the ticket (it stays in Jira). Needs the right to reply and to change the
  ticket (team scope); light agents can't. Each writes a system line ("Jira issue SUP-12
  created by Neha"). At most 10 per ticket. 409 when Jira isn't installed or the issue is
  already there; 422 when Jira refuses; 503 when it doesn't answer.
- Slack alerts (W20): when a ticket is created Urgent or High, or a change makes it Urgent
  or High, the worker posts one line: priority, number (linked to
  `<CEDESK_APP_URL>/tickets/<id>`), subject and team, escaped so a subject can't mention
  anyone or make a link. Sent after the change commits (so after the rules ran), retried
  by the outbox; a webhook Slack refuses fails at once and is listed in
  `GET /outbox/failed`.
- Frontend: the alert's link assumes the agent app opens a ticket at `/tickets/<id>`.
- Migration 0045: `hd_app_install.app` also takes `jira` and `slack_alerts`;
  `hd_jira_issue` (forced RLS).

## 2026-11-12: Apps: Shopify and Stripe, and the sidebar's orders and payments (Phase 3, PL7, C12)

- New (Settings): `GET /apps` lists the apps (`shopify`, `stripe`) with what each needs
  (`settings_fields`, `credential`, `credential_help`), whether it is installed, and
  `blocked` when it can't be (Cevanos connected). `PUT /apps/{app}` `{settings, secret}`
  installs it, or changes its settings and credential: the credential is checked with the
  provider first (422 when refused, 503 when it doesn't answer), then kept encrypted; only
  `secret_hint` (`…` and the last 4 characters) is shown again. Shopify: `settings: {shop:
  "acme"}` (a full `acme.myshopify.com` address works too) and an Admin API access token
  with `read_orders` and `read_customers`. Stripe: no settings, a restricted key (`rk_...`)
  with read access to Customers and Charges (an `sk_...` key works too). `DELETE
  /apps/{app}` uninstalls it and deletes the credential (404 when not installed). Audited:
  area `apps`, actions `installed`, `changed`, `uninstalled` (never the credential).
- New (anyone who can read the ticket): `GET /tickets/{id}/orders` and `GET
  /tickets/{id}/payments`: the ticket customer's latest 5 Shopify orders (`number`,
  `payment`, `fulfillment`, `total`, `currency`, `items`, `url` into the shop's admin) and
  Stripe charges (`amount`, `currency`, `status`, `refunded`, `url` into the dashboard),
  found by email, read live (10 s at most) and never stored. They never fail because of
  the provider: `{source, available, message}` says why there is nothing (no app, no
  customer email yet, the provider refused or didn't answer).
- With Cevanos connected (md D16), Shopify and Stripe can't be installed (409) and the
  cards answer `source: "cevanos", available: false`: Cevanos's integrations fill them
  once Cevanos serves them over `/v1` (with the Cevanos AI features).
- Calls go out GET only, through the egress guard (public addresses only, no redirects):
  `<shop>.myshopify.com` is built from the shop name, Stripe is `api.stripe.com`.
- Migration 0044: `hd_app_install` (forced RLS). Jira and Slack alerts come next;
  Calendly is on the cut line.

## 2026-11-12: Outgoing webhooks (Phase 3, PL3-PL6)

Admin only, signed in (not with an API key): a webhook sends ticket data out of CeDesk.

- New: `POST /webhooks` `{url, events, enabled?}` → 201 with `secret` (`whsec_...`, shown
  this once; kept encrypted, `secret_hint` afterwards). The URL must be https with a public
  host name (no IP address, no user or password, nothing that resolves to a private,
  loopback or link-local address: checked when saved and again before every send).
  `events`: any of `ticket.created`, `ticket.updated`, `ticket.resolved`,
  `message.created`. At most 20 per workspace (409). `GET /webhooks`;
  `PATCH /webhooks/{id}` `{url?, events?, enabled?}`; `POST /webhooks/{id}/secret` (a new
  secret, shown once; the old one stops at once); `DELETE /webhooks/{id}` (204; its queue
  and log go too). Audited: area `webhooks`, actions `created`, `changed`,
  `secret_changed`, `deleted` (never the secret).
- Each delivery is a POST of the event as JSON (PL5): `{event, ticket: {id, number,
  subject, status, priority, team, topic}, id, occurred_at}`; `ticket.updated` adds
  `changes` (the fields that changed); `message.created` adds `message: {id, kind,
  author_member_id}`, only for customer and agent replies (never notes), and never the
  text: read it with `GET /tickets/{id}`. This is how a system using the inbound API
  (`/inbound/tickets`) hears about agents' replies.
- Headers: `X-CeDesk-Event`, `X-CeDesk-Delivery` (the same on every retry: drop repeats),
  `X-CeDesk-Timestamp` (unix seconds), `X-CeDesk-Signature: sha256=<hex HMAC-SHA256(secret,
  "<timestamp>.<body>")>`. Receivers check the signature and that the timestamp is within 5
  minutes (the timestamp is signed, so an old delivery can't be replayed as new).
- A 2xx answer within 10 s is delivered; redirects are not followed. Otherwise it is tried
  again after 1 min, 5 min, 30 min, 2 h and 12 h; after the 6th try it has failed. Each URL
  has its own queue: one that is down never holds up the others. A webhook turned off
  stops getting new events; what was queued for it is marked failed, not sent.
- New: `POST /webhooks/{id}/test`: a signed `ping` (`{event: "ping", id, occurred_at,
  webhook: {id}}`) sent now, one try, the answer returned and logged.
- New (PL6): `GET /webhooks/deliveries?state&webhook_id&cursor&limit`, newest first, each
  with `body` (exactly what is sent), `state` (pending, delivered, failed), `tries`,
  `next_try_at`, the last status, time and error, and `attempts` (every try: when,
  status, ms, error, the first 300 characters of the answer). `POST
  /webhooks/deliveries/{id}/retry` sends a failed one again with a full set of tries (404
  for any other).
- The worker (`cedesk worker`) sends them: no new process or setting.
- Migration 0043: `hd_webhook`, `hd_webhook_delivery`, `hd_webhook_attempt` (forced RLS).
## 2026-11-12: Imports: keep syncing until go-live, import history, attachments (Phase 2, M7, M9, M10)

New (Admin only, Settings): the three things that were left of the imports.

**Keep syncing until go-live (M9).**
- `POST /imports/connections/{id}/run` takes `sync: true`. After the first import the run stays
  `done` with `sync_on: true` and the credentials are kept. Every 5 minutes the worker asks
  the source what changed since the last look (a little before it, so nothing is missed): a new
  ticket is imported; a ticket already imported gets only its new messages (matched by the
  source's message ids, so nothing is made twice) and the source's current status. Intercom,
  Zendesk, Freshdesk, Gorgias and Help Scout; 422 for a CSV file. A look the source can't
  answer (a revoked key) does not end the sync: `last_error` says why, the history shows it
  once, and it is tried again in an hour. 409 when starting a run on a connection that is
  syncing: stop the sync first.
- `POST /imports/runs/{id}/sync-now` -> 202: the next look is due at once. 409 when the run
  isn't syncing or its first import is still running.
- `POST /imports/runs/{id}/sync-stop` -> the run, with `sync_on: false`: go-live. Syncing stops
  and the stored credentials are deleted, so CeDesk keeps no access to the old help desk (while
  the first import is still running, only the sync is turned off and the credentials go when
  it ends). 409 when the run isn't syncing.
- `GET /imports/runs/{id}` and the run in the other answers have `last_sync_at`.

**Import history (M10).**
- `GET /imports/history?limit=&cursor=` -> `{runs, next_cursor}`, newest first. A run:
  `id`, `connection_id`, `source`, `account` (or the file's name), `result` (`running`,
  `finished`, `syncing` or `failed`), `started_by_id`, `started_by`, `started_at`,
  `finished_at`, `kinds`, `counts`, `sync_on`, `last_sync_at`, `last_error`.
- `GET /tickets` has `imported`: `any` for every imported ticket, or one source (`intercom`,
  `zendesk`, `freshdesk`, `gorgias`, `helpscout`, `csv`). 422 for anything else. Imported
  tickets also carry the tag `imported-<source>`.
- Finish, failure and sync stop are now in the audit log too (area `imports`), as well as
  connect and start.

**Attachments (M7).** A message's files are copied into storage and shown on the message
like any other attachment (scanned for viruses the same way). A file over 25 MB, or one the
source no longer serves, is kept as a link in a system line under its message ("Attachment
kept as a link (over 25 MB): ..."). At most 20 files are copied per message. A message that
is only files is kept (its text is "(attachment)"). `counts.tickets` has `files` and
`files_linked`; during a sync, `counts.sync` has `created`, `updated`, `new_messages`, `files`
and `files_linked`. Files are read from the source over https only, every address checked
(public only), a redirect followed at most 3 times and the account's key sent only to the
account's own host.

No migration: nothing in the database changes.

## 2026-11-12: API keys, the public REST API and the inbound API channel (Phase 3, PL1, PL2, C3)

Other systems call the same `/api/v1` routes as the app, with an API key instead of a
sign-in: `Authorization: Bearer cdk_...`.

- New (Admin, signed in; a key can't use these): `POST /api-keys` `{name, access}` → 201
  with `key`, shown this once (CeDesk keeps its SHA-256 and last 4 characters);
  `GET /api-keys` (live first, then revoked; `hint` `cdk_…abcd`, `created_by_name`,
  `last_used_at` to the minute, `revoked_at`); `DELETE /api-keys/{id}` → 204, the key answers
  401 from then on. Audited: area `api_keys`, actions `created` and `revoked` (name, level
  and hint; never the key).
- What a key does: it acts as the Admin who made it, within its `access`:
  - `read`: GET only.
  - `read_write`: also writes on tickets (messages, notes, tags, fields, status, assign,
    macros, ticket tools), `/contacts`, `/tasks`, `/time`, and `/inbound/tickets`.
  - `admin`: also writes on `/teams`, `/ticket-types`, `/saved-replies`, `/macros`,
    `/rules`, `/article-categories` and `/articles`.
  - Reads: those, plus `/reports`, `/members`, `/agents`, `/attachments`, `/files` and
    `GET /me` (who the key acts as).
  - Anything else answers 403 with the reason: sign-in, `/me/...` (password, 2FA,
    status), members, roles, security, SSO, Cevanos, email addresses, imports, privacy,
    audit, sandbox, the live stream, `/api-keys`. A key never approves.
  - System lines and the audit log name the key: `Priority set to High by Admin (API key
    "Shop sync")`.
  - The workspace's IP list (S4) applies to keys. A key stops (401) when revoked or when
    the member who made it is deactivated.
- Rate limit (PL2): 700 requests a minute per workspace, all its keys together (setting
  `CEDESK_API_KEY_LIMIT`); over it, 429 with `Retry-After`. Requests by people aren't
  counted.
- New (C3, a `read_write` or `admin` key): `POST /inbound/tickets` `{contact {email, name},
  message, subject?, priority?, type_id?, team_id?, fields?, tags?, external_id?}` → 201
  `{ticket_id, number, created}`. A ticket on the `api` channel made as the customer:
  card numbers removed, triage, rules, SLA and routing run, line "Ticket created by Priya
  (api)". The subject defaults to the first 60 characters of the message. The same
  `external_id` again → 200 with the same ticket, `created: false`. No assignee: routing
  picks.
- New (C3): `POST /inbound/tickets/{id}/messages` `{message, external_id?}` → 201
  `{message_id, outcome}`: the customer's reply (reopens a resolved ticket; a thank-you
  keeps it resolved; reply rules run). The same `external_id` again → 200, `outcome:
  duplicate`. 409 on a ticket that didn't come in through the API, or was merged (the
  message names the ticket it went into). 404 for another workspace's ticket.
- Both inbound routes answer 403 to a person signed in: agents reply or add notes.
  Agents' replies on `api` tickets aren't sent anywhere by CeDesk; the system reads them
  with `GET /tickets/{id}` (webhooks: PL3).
- Migration 0042: `hd_api_key` (forced RLS).

## 2026-11-12: Fix: notifications failed after live updates (C11, P7)

- Since live updates (migration 0040), any change that notifies an agent (auto-assignment,
  @mention, customer reply, task alerts) answered 500 and was not saved. Two causes in the
  `notification` stream event: the ticket id was sent as two types in one query, and the
  event name `notification` broke the event table's name rule (it asked for a dot).
- Fixed in the query and by migration 0041, which lets an event name be one word. No API
  change; the stream's `notification` event now arrives as documented.


## 2026-11-12: Reports: more metrics, Governance link, article votes, CSV (Phase 3, R3-R5, R7, R8)

Who: Supervisors, Admins and custom roles with `reports` (as the team report). A
`team_only` role sees its own team in the ticket reports (another team is 404) and every
article in the article report. Every report takes `from` and `to` (default: the 30 days up
to now; with a time zone; at most 366 days; 422 otherwise).

- New: `GET /reports/metrics?from&to&team_id` (R3, R4, R5):
  - `summary`: `open` (the backlog now); `one_touch`, `one_touch_measured`,
    `one_touch_percent` (resolved in the period with exactly one reply from a team member
    and never reopened; chat history copied in from Cevanos is not a reply);
    `reopened`, `reopen_measured`, `reopen_rate_percent` (created in the period and resolved
    at least once: the share reopened); `time_logged_minutes`, `billable_minutes` (logged in
    the period, by anyone). Imported tickets are left out of one-touch and reopen; merged
    tickets are left out everywhere. A `%` is `null` when there is nothing to measure.
  - `backlog_by_age`: Open or Pending now, `under_1h`, `1h_4h`, `4h_24h`, `over_1d` (each
    bucket from its lower bound, inclusive, to its upper bound).
  - `channels`, `topics`, `sentiment`: `{value, label, created, open}` per bar; every
    channel and keyword topic is listed (zeros included, fixed order); `value: null` with
    label "Not set" is last when some tickets have none.
  - `agents`: per active member who takes tickets (light agents not listed; with `team_id`,
    that team's members): `logged_minutes`, `billable_minutes`, `open_tasks`,
    `overdue_tasks` (now).
  - `governance_url`: the Governance report in Cevanos, only when this workspace has
    connected Cevanos; else `null`. CeDesk only links to it (R5). AI numbers (AI7) come
    with the Cevanos AI features.
- New: `GET /reports/articles?from&to` (R8): votes cast or changed in the period (a visitor
  has one vote per article; their latest answer counts): `votes`, `helpful`,
  `not_helpful`, `helpful_percent`, `articles_voted`, and `articles` (most votes first, at
  most 500; `truncated` when more had votes): `{article_id, title, category, status,
  votes, helpful, not_helpful, helpful_percent}`.
- New on all three reports (`/reports/team`, `/reports/metrics`, `/reports/articles`):
  `?format=csv` (R7) answers the same report as a CSV attachment
  (`cedesk-<report>-report-<from>-to-<to>.csv`, UTF-8 with a byte order mark): the name and
  period at the top, then one section per table (title row, header row, blank row
  between). Text that a spreadsheet would run as a formula (starting with `=`, `+`, `-`,
  `@`) is written with a `'` in front. Any other `format` is 422.
- Server setting: `CEDESK_CEVANOS_APP_URL` (default `https://cevanos.ai`), the Cevanos web
  app the Governance link points into; https outside development.

## 2026-11-12: Live updates: a stream of changes for agents and portal customers (Phase 2, C11, P7)

New (agents): `POST /stream/ticket` -> 201 `{ticket, expires_in: 60}`, then `GET /stream?ticket=...`
opens a Server-Sent Events stream (`text/event-stream`). A browser's EventSource can't send an
Authorization header, so the ticket stands in for it: it is random, lasts a minute and works once,
so the session token never goes in an address. A client that can send headers may use it the same
way. 401 when the ticket is unknown, used, expired or its sign-in ended; 429 with `Retry-After`
when the person already has 5 streams open.

New (portal customers): `POST /portal/stream/ticket` (portal token) and `GET /portal/stream?ticket=...`.

What a stream sends is that something changed, never what it says: an event carries ids and the
names of what changed, never a subject, a message text, an address or a name. Fetch the ticket
through the normal API; it applies the same permissions as always.

- Frame: `id: <n>`, `event: <kind>`, `data: <json>`. Send the last `id` back as the `Last-Event-ID`
  header (an EventSource does it by itself on reconnect) or as `?last_event_id=` to carry on
  without losing one. An id may repeat after a reconnect: ignore one you have seen. A first
  line `retry: 3000` tells the browser how long to wait before it reconnects.
- `event: reset`: your last id is older than the 24 hours kept (or isn't one): refetch what you
  show, then go on. `event: end` with `{"reason": "signed_out"}`: the sign-in ended; don't
  reconnect. A line starting with `:` is a heartbeat, every 15 seconds.
- A role limited to one team's tickets only gets that team's events (and their own
  notifications); a role change applies within a minute. A stream looks for new events about
  once a second.

Agent kinds (`data` has `ticket_id`, and `number` where the ticket's is known):

| `event` | `data` besides the ticket |
|---|---|
| `ticket.created` | |
| `ticket.updated` | `changes`: the fields that changed (`status`, `priority`, `team_id`, ...) |
| `ticket.resolved` | |
| `message.created` | `message_id`, `message_kind` (customer, agent, ai, note, system) |
| `assignment.changed` | `from`, `to`, `by`: member ids, or null |
| `chat.accepted` | `by`: an agent clicked Accept on a Cevanos chat |
| `chat.taken_over`, `chat.closed`, `chat.reopened` | the state of a Cevanos chat (P7) |
| `notification` | `notification`: its kind (assigned, mention, customer_reply, ...) |

Portal customers only get, for their own tickets: `message.created` for a customer, agent or AI
message (never a note or a system line), `ticket.updated` with `changes: ["status"]`, and
`ticket.resolved`.

- Not sent to anyone: `security.alert` (the email to the Admins) and contact changes.
- Events are kept 24 hours; the worker removes older ones. New migration 0040 (`hd_event_log`,
  `hd_stream_ticket`, both with row-level security).
- Deploy: Caddy sends `/api/v1/stream` and `/api/v1/portal/stream` unbuffered and uncompressed;
  CORS allows the `Last-Event-ID` header.


## 2026-11-12: Audit log, privacy export and erase, sandbox (Phase 3, S9-S11)

**Audit log (S9)**: every settings change is recorded with who, when, from which IP
and what changed. Needs the `settings` right.
- `GET /audit?area=&before=&limit=`: newest first, `{entries, next_before, areas}`. Each
  entry: `{seq, at, actor_id, actor_name, ip, area, action, target, target_id, detail}`.
  `detail.changes` is `{field: [before, after]}`; secrets (passwords, keys, the SSO
  certificate, webhook secret) show `"(hidden)"`; long values are cut to 300 characters.
  Areas: members, roles, security, sso, two_factor, teams, ticket_types, routing, sla,
  rules, macros, saved_replies, email (addresses and signatures), portal, help_center,
  triage, cevanos, sandbox, privacy, imports (connect, start, close). Unknown `area`: 422.
- `POST /audit/verify` → `{ok, checked, broken_at, message}`: entries are hash-chained;
  an edited or removed entry shows as `broken_at`.
- `GET /audit/export.csv?area=`: CSV, oldest first (seq, when (UTC), who, ip, area,
  action, what, changes). Cells that would start a spreadsheet formula get a `'`.
- Changes made from the server's command line (`clear-ip-allowlist`) show as "Server
  (command line)" with no IP. Entries can't be changed by the app.

**Privacy (S11)**: Admins only (`manage_access`). Audited by contact id (never the
address).
- `POST /privacy/export` `{contact_id}` or `{email}` → 201 `PrivacyRequest`. The file:
  the customer, every ticket with every message (internal notes too, kind `note`), file
  names and ratings. `GET /privacy/requests/{id}/file` downloads it (JSON, signed in)
  for 7 days; then 409.
- `POST /privacy/erase` `{contact_id, confirm_email}` → 201 `PrivacyRequest` with
  `counts`. Name and address become "Erased customer" / `erased-<id>@erased.invalid`;
  every message, subject and field on their tickets, rating comments, task, approval and
  notification texts, time notes and queued emails become `(erased)` (queued emails are
  stopped); files and their exports are deleted from storage (download: 409 "This file
  was erased ..."); portal sign-ins end; events not sent yet are stopped; the import
  link is removed, so a later import makes a new contact. Ticket counts, reply times,
  scores and time logged stay. `confirm_email` doesn't match: 422; already
  erased: 409. If they write again they become a new contact. A chat kept in Cevanos must
  be erased in Cevanos.
- `GET /privacy/requests?limit=` → newest first: `{id, kind, contact_id, requested_by,
  requested_by_name, requested_at, customer_erased, file_ready, size, expires_at, counts}`.
- Files: new `scan_status` value `erased` (blocked like `infected`).

**Sandbox (S10)**: the `settings` right. One sandbox per workspace.
- `POST /sandbox` copies the live rules, macros and saved replies (409 if one exists);
  `GET /sandbox` (404 if none) → `{rules, macros, saved_replies, created_at, updated_at,
  updated_by_name}`; `DELETE /sandbox`.
- `PUT /sandbox/{rules|macros|saved_replies}` `{items}`: the whole section in order,
  checked as on the live pages (422 "Item 2: ..."). Keep `id` to change a live item,
  leave it out to add, drop an item to remove it. Nothing live changes.
- `GET /sandbox/compare` → per section `{added, changed: [{id, label, changes}], removed,
  order_changed}` and `same`.
- `POST /sandbox/try` → the live and the sandbox rules run on 5 sample new tickets, side
  by side: `[{sample, text, channel, live, sandbox, same}]`, each result `{lines, type,
  team, priority, status, tags}`. Nothing is saved.
- `POST /sandbox/deploy`: all or nothing; each added, changed, removed or reordered item
  gets its own audit entry, then "Sandbox deployed". Returns what changed; the sandbox
  becomes a fresh copy. 422 when there's nothing to deploy or an item no longer fits
  ("Nothing was deployed. Macros: ..."); 409 when two names would clash while saving.
## 2026-11-12: Imports from Intercom, Zendesk, Freshdesk, Gorgias and Help Scout (Phase 2, M1-M8)

No new route: `POST /imports/connections` now accepts these five sources, and the rest of the
flow (discover, dry run, run, close) is as for a CSV file. Read-only: nothing is ever written
back to the source. HubSpot and Zoho Desk are not offered (Phase 3).

What `POST /imports/connections` `{source, settings, credentials}` needs per source:

| source | `settings` | `credentials` |
|---|---|---|
| `intercom` | `region`: `us` (default), `eu` or `au` | `token`: an access token |
| `zendesk` | `subdomain`: `acme` | `email`, `token`: an API token |
| `freshdesk` | `domain`: `acme`; `include_archived`: `"true"` to import archived tickets (see below) | `api_key` |
| `gorgias` | `domain`: `acme` | `email`, `api_key` |
| `helpscout` | none | `app_id`, `app_secret` (OAuth app; the token is fetched by the server); optional `docs_key` for help articles |

- The account name is the part before the vendor's domain. `acme`, `acme.zendesk.com` and a
  pasted `https://acme.zendesk.com/agent` are all read as `acme`; anything that isn't a plain
  name (a dot, `@`, `#`, a port, an IP address, another domain) is a 422. The server only ever
  calls the vendor's own domain, over https, never follows a redirect, and refuses a host that
  resolves to a private, loopback or link-local address.
- 422 when the credentials are missing or the source refuses them, naming what's missing; 503
  when the source can't be reached.
- `discover` and `dry-run` return `warnings` that matter before running, for example: Freshdesk
  archived tickets, Help Scout without a `docs_key` ("Add a Docs API key to import help
  articles."), spam conversations that are skipped, and counts that are estimates.
- What each source brings: contacts, tickets with every message (a private or internal note
  is a note), tags, custom fields, the group or team (for `team_map`), the assignee (matched
  by email) and the customer rating where the source has one. Help articles and saved replies
  where the source has them (Intercom has no saved replies; Gorgias articles aren't imported).
- Status: open and active are open; pending, on hold and snoozed are pending; solved and
  closed are resolved. A status the source has that CeDesk doesn't is imported as open.
- Freshdesk: closed tickets are archived after 120 days and Freshdesk has no way to list them,
  so by default they are **not** imported. With `settings.include_archived = "true"` every
  ticket number is tried, one request each: slow, and it uses the account's Freshdesk API
  quota. Zendesk's incremental export is used for tickets.
- Rate limits: a 429 pauses the run for the source's Retry-After and goes on from the same page.
- Not in this change: attachments (files on source messages are not copied yet), and keeping a
  source in sync until go-live.


## 2026-11-12: Imports from other help desks: framework and CSV (Phase 2, M1-M8)

All routes are Admin only (Settings). The first source is a CSV file; Intercom, Zendesk,
Freshdesk, Gorgias and Help Scout follow on the same routes (`connect` answers 422 "isn't
available yet" until then; HubSpot and Zoho Desk come in Phase 3 and aren't offered). The flow is connect (or upload) → discover → dry run → run.

- New (Admin): `POST /imports/csv?filename=` with the CSV file as the request body (not a
  form). 201 `{id, source, label, state, credentials_hint, created_at}`; 422 for a file that
  isn't UTF-8 or lacks a required column; 413 over 25 MB. One row per message, grouped by
  `ticket_id`. Required: `ticket_id`, `subject`, `requester_email`, `message_from`
  (customer, agent, note), `message_body`, `message_created_at` (ISO 8601). Optional: `status`,
  `priority`, `channel`, `team`, `tags` (`;`), `ticket_created_at`, `resolved_at`,
  `requester_name`, `assignee_email`, `csat_score`, `csat_comment`, `message_id`,
  `author_name`, `author_email`, `field.<key>`. A row that can't be read is listed in
  `warnings` and left out. The file is deleted when the run ends.
- New (Admin): `POST /imports/connections` `{source, settings, credentials}`: checks the
  credentials with the source and keeps them encrypted (only the last 4 characters are
  ever shown). 201; 422 when the source refuses them; 503 when it can't be reached.
- New (Admin): `GET /imports/connections/{id}/discover` → counts, the source's groups with
  the team each probably maps to (by name, only a team that exists), the status map, and
  `warnings`. 409 when the connection was closed.
- New (Admin): `POST /imports/connections/{id}/dry-run` `{kinds?, team_map?}` → what a run
  would add (`will_create`), what this source brought before (`already_imported`) and
  `warnings` such as "No team picked for 'Shipping'.". Saves nothing. 422 for an unknown
  kind or team.
- New (Admin): `POST /imports/connections/{id}/run` `{kinds?, team_map?}` → 202 with the run
  (`state` queued → running → done or failed). The worker does it in the background, in
  slices, resuming at the page it was on after a crash or a pause (a source's 429 pauses
  it for Retry-After). 409 when this connection already has a run in progress. Start a
  failed run again: records already imported are skipped.
- New (Admin): `GET /imports/runs/{id}` → `{state, kinds, counts, sync_on, last_error, ...}`;
  `counts` per kind has `created` and `skipped` (tickets also `unknown_agent_messages`;
  a CSV also `rows_left_out`).
- New (Admin): `POST /imports/connections/{id}/close` (204): deletes the stored credentials
  or file now. The history stays. 409 while a run is in progress.
- What an imported ticket is: its own dates, status, tags, custom fields and CSAT; source
  `csv` (etc.) and `source_id` so running again makes no duplicates; the tag
  `imported-<source>`; a first system line "Imported from … with full history · group ·
  source ID … · was …". It is not routed, no rule runs, and it sends no notification,
  outbox event or webhook. Triage runs and card numbers are removed from customer text.
  Agents are matched by email; one who isn't in CeDesk keeps their name on their messages
  ("Sana K. (CSV file, not in CeDesk)") and the ticket stays unassigned. Imported tickets
  stay out of the report's time metrics; their CSAT counts. Ticket numbers are new
  (T-numbers); the old id is `source_id`.
- Changed: `hd_csat.source` (see `csat` on a ticket) can now be an import source.
- `Idempotency-Key` is accepted on `POST /imports/csv`, `POST /imports/connections` and
  `POST /imports/connections/{id}/run`: a repeat returns what the first made (header
  `Idempotent-Replayed: true`), the same key with a different request is 422. Without a key,
  a repeated connect makes a second connection, and a run can't be started twice on one
  connection (409).
- Imported tickets are never alerted for an SLA breach (their times come from the old desk,
  as in the team report). This shipped with the foundation (migration 0038).

## 2026-11-12: Custom roles, security settings, 2FA and SAML single sign-on (Phase 3, A3-A5, S1-S6, S8)

New error codes (all 403, `error.code`): `IpNotAllowed`, `PasswordExpired`,
`TwoFactorRequired`, `TwoFactorSetupRequired`, `SsoRequired`. Members, roles and every
security setting below are for Admins only (new right `manage_access`); a custom role
with the settings right never gets them.

**Custom roles (A3-A5)**
- `GET/POST /roles`, `PUT/DELETE /roles/{id}`: `{name, reply, assign_any, reports,
  settings, approve, scope, team_id}`. Every custom role reads tickets, adds notes, edits
  fields and lists members; `reply` adds replying, creating tickets and taking tickets
  (routing and assigning skip a role without it); `assign_any` assigns to anyone.
  `scope`: `all`, `team_edit` (edit the team's tickets, view the rest) or `team_only`
  (other teams' tickets are hidden). A scoped role needs `team_id`. Name taken: 409. A
  role in use can't be deleted (409), nor a team a role works on.
- Give one: `PATCH /members/{id}` (or `POST /members`) `{role: "custom", role_id}`.
  Members now have `role_id`, `role_name` and `two_factor`. Changes apply on the next
  request, no new sign-in.
- `GET /me` has `access`: `{role, role_name, actions, scope, team_id, team_name}`.
- A scoped role is never routed or assigned another team's tickets (422 "Ravi's role
  works on Shipping's tickets only ..."), and opens tickets for its own team only (its
  team is used when none is sent; 422 for another). A child ticket can go to any team.
- `team_only`: other teams' tickets are 404 everywhere (ticket, messages, files, tools,
  Related card) and missing from lists, tab counts and the customer's tickets; the team
  report shows its own team only. `team_edit`: other tickets can be read and noted, every
  change is 403 with the reason.
- Ticket detail has `can_edit` and `view_only_reason` ("Your role Billing desk can edit
  Billing tickets only.", or "... can read tickets and add notes only." for light agents).

**Security settings (S3-S6)**: `GET/PUT /security-settings` (only the fields sent change;
the rest keep their saved values)
- `password_min` 8-64 (default 10): new passwords only. `password_expiry_days` null, 90
  or 180: sign-in then has `password_expired: true` and only `GET /me`,
  `POST /me/password` and sign-out work (403 `PasswordExpired`).
- `session_length`: `1h_idle`, `8h`, `12h` (default) or `7d`. A shorter setting also ends
  longer open sessions. `1h_idle` ends a session after an hour without use (at most 7 days).
- `ip_allowlist`: CIDR blocks or addresses (up to 100), checked at sign-in and on every
  signed-in request (403 `IpNotAllowed`). Saving a list without your own address is 422.
  `POST /security/test-my-ip` `{ip_allowlist?}` → `{ip, allowed}`.
- `attachments_need_sign_in`: download links become `GET /attachments/{id}/content` (and
  `GET /portal/attachments/{id}/content`), which need the Bearer token; the link answers
  have `needs_sign_in: true`. These content routes always work for signed-in callers.
- Locked out by the IP list (every Admin)? On the server: `uv run cedesk
  clear-ip-allowlist --workspace <slug>` (the Admins are emailed).
- `admin_alerts` (default on): every Admin is emailed when a member is added, deactivated
  or reactivated, a member's role changes, the IP list, 2FA rule or SSO setup changes, a member's 2FA is reset, or
  the alerts are turned off (outbox event `security.alert`, sent by the worker).
- Score (S8): `GET /security/score` → `{score, level, items}`: SSO enforced 20, 2FA
  required 25, IP list 15, passwords 12+ characters 10, card redaction 10, and 5 each for
  sign-out not 7 days, files need sign-in, Admin alerts, portal email domains. Level
  healthy 80+, recommended 50-79, critical under 50; each item healthy / critical (big
  items off) / recommended.

**Two-step sign-in (S2)**, authenticator app (TOTP) with 10 recovery codes
- Set up: `POST /me/2fa/setup` → `{secret, otpauth_uri}` (show the QR); `POST
  /me/2fa/confirm` `{code}` → `{recovery_codes}` (shown once; your other sessions end).
  `GET /me/2fa` → `{enabled, required, recovery_codes_left}`. `POST
  /me/2fa/recovery-codes` `{code}` → a new set. `POST /me/2fa/disable` `{code}` (403 when
  the workspace requires it).
- Sign-in with 2FA on: the answer has `two_factor_required: true` and a token that only
  works for `POST /auth/2fa` `{code}` (6 digits or a recovery code) for 10 minutes;
  everything else is 403 `TwoFactorRequired`. Wrong codes count toward the 10-try lockout;
  a code works once.
- `require_2fa` in the security settings (turn it on for yourself first): members without
  2FA can only set it up (403 `TwoFactorSetupRequired`); `GET /me` has
  `two_factor_setup_required`.
- Admin: `POST /members/{id}/2fa/reset` → 204 (turns it off, signs them out everywhere).

**SAML single sign-on (S1)**
- Admin: `GET/PUT /sso-settings` `{enabled, enforced, idp_entity_id, idp_sso_url,
  idp_cert}`; the answer also has `sp_entity_id`, `acs_url`, `metadata_url` to give the
  identity provider. `enforced`: password sign-in is 403 `SsoRequired` for everyone except
  Admins.
- Sign-in page: `GET /sso/{workspace}` → `{enabled, enforced, start_url}` (no sign-in).
  Open `start_url` (optionally `?next=/tickets/...`) in the browser. After the identity
  provider, the browser lands on `<app_url>/sso/callback#token=...&expires_at=...&next=...`
  or `#error=...`. Members must already exist (matched by email). The start sets a
  short cookie (`cedesk_sso`, only for the ACS URL); an answer posted from a browser
  without it is refused, so nobody can sign you into their account.
- `GET /sso/{workspace}/metadata`: our SP metadata XML.
- New setting `CEDESK_API_URL`: the API's public address for the ACS URL.

## 2026-11-12: Ticket tools: merge, links, child tickets, approvals, tasks, time (Phase 3, X1-X4, X6, X8, X9)

Light agents read all of these but change none (403). Every change writes a grey line.

- Merge (X1): `POST /tickets/{id}/merge` `{into}` → the ticket merged into. The customer,
  agent, AI and note messages are copied into it in time order (their files move with
  them), and so do its open tasks and waiting approvals (line "Moved from T-1004: 2 open
  tasks, 1 waiting approval"); the merged ticket is resolved with `merged_into_id` set and a line "Merged into
  T-1005 by Neha". No CSAT and no events come from it. 422 into itself; 409 when the
  target is resolved or merged, the ticket was already merged, it is a live Cevanos chat
  (resolve it first), or it has open child tickets.
- Related card: `GET /tickets/{id}/related` → `{parent, merged_into, children, links,
  merged_from}`, each ticket as `{id, label, subject, status, assignee_name, team_name}`
  (lists newest first, up to 50).
- Links (X2): `POST /tickets/{id}/links` `{ticket_id}` → 201 the Related card (both ways;
  linking again changes nothing). `DELETE /tickets/{id}/links/{other_id}` → 204 (404 if
  not linked).
- Child tickets (X3): `POST /tickets/{id}/children` `{team_id, subject?, note?,
  assignee_id?}` → 201 the new ticket (takes `Idempotency-Key`). It copies the customer,
  type and fields; channel `email` if the parent's is email, otherwise `portal`;
  `parent_id` is set; the note (default "Opened from T-1001: …") is its first message, a
  private note. Rules and routing run as on any new ticket, so a rule can still move it to
  another team. The parent gets "Child ticket T-1012 created for Shipping by Neha".
- X4: resolving a ticket with an open child is 409 ("Resolve the child tickets first:
  T-1012 still open."), from Resolve, the status field and macros (a macro then runs no
  step). A rule that would resolve it leaves the status as it was (its other steps run)
  and writes "Status not changed: …". Resolving or merging a child writes "Child ticket T-1012 resolved by Chetan" on the parent
  and notifies the parent's assignee (new notification kind `child_resolved`).
- Approvals (X6): `POST /tickets/{id}/approvals` `{approver_id, what?, amount?,
  currency?}` → 201. `what` defaults to "Refund of ₹1,500 for order #1042" from the amount
  and the ticket's `order_id` field (422 when there is neither). The approver must be able
  to approve (Supervisor or Admin), active, and not you (422). They get a notification
  (kind `approval`). `POST /approvals/{id}/decide` `{decision: approve|reject, note?}`:
  the named approver or an Admin, never the requester (403); a decided request is 409.
  The requester is notified. `GET /tickets/{id}/approvals` (newest first),
  `GET /approvals/waiting` (mine to decide, oldest first). A Cevanos Governance hold (X7)
  is not passed on yet: it needs a Cevanos `/v1` route.
- Tasks (X8): `POST /tickets/{id}/tasks` `{text, owner_id?, due_in?: 1h|4h|tomorrow,
  due_at?}` → 201 (owner default: you; not a light agent; "tomorrow" is 9:00 next day in
  the SLA calendar's time zone; `due_at` needs a time zone). The owner is notified (kind
  `task`). `PATCH /tasks/{id}` `{text?, owner_id?, due_in?, due_at?, done?}` by the owner,
  the person who added it, or a Supervisor/Admin. Tasks carry `overdue`. `GET
  /tickets/{id}/tasks` (open first), `GET /tasks/mine` (my open tasks, due soonest first).
  The worker tells the owner once when a task passes its due time (new notification kind
  `task_overdue`, "Task overdue on T-1001: …"); a new due time missed again alerts again;
  a due time set in the past by hand is never alerted.
- Time log (X9): `POST /tickets/{id}/time` `{minutes 1-1440, note?, billable}` → 201.
  `GET /tickets/{id}/time` → `{total_minutes, billable_minutes, entries}`. `DELETE
  /time/{id}`: your own; an Admin can remove any.
- `hd_notification.kind` gains `approval`, `task`, `task_overdue` and `child_resolved`.

## 2026-11-12: Macros change the type; rules on the SLA (Phase 2, W14, W15, W18)

- Macros: new step `{"kind": "set_type", "type_id": "...", "only_if_empty": false}`, as in
  rules. Fields the new type lacks are cleared, each with a line. Needs the right to change
  fields (not light agents). A deleted type shows in `problems`; saving one is a 422.
- Rules: new event `sla_breached`: runs when an open ticket's SLA clock runs out (the
  worker, once a minute, once per clock), before the breach alert, so the alert goes to
  whoever has the ticket after the rules (a rule that moves the team re-routes it).
- Rules: new condition `{"kind": "sla_in", "states": [...]}` (on_track, close, breached,
  met): the clock the SLA pill shows. 422 on `created`.

## 2026-11-11: SLA editors, breach alerts, checking support addresses (Phase 2, W10-W12, W14, C10)

- New (Admin): `PUT /sla/policies` `{policies: [{name, enabled, vip_only, channels,
  priorities, first_reply_minutes, resolve_minutes}] | null}`: the whole ordered list
  (first enabled match wins). The last one must be on with no conditions; no other may
  match every ticket; names once; channels from email, web, portal, api, chat, phone,
  whatsapp, slack. `null`: back to the three built-in policies. 422 with a message.
- New (Admin): `PUT /sla/calendar` `{timezone, days, opens, closes, always_open}`.
- New (Admin): `POST /holidays` `{day, name}` (201; 409 when the day has one),
  `PATCH /holidays/{id}`, `DELETE /holidays/{id}` (204).
- Changed: `GET /sla` holidays now carry `id`. Every settings change above (and targets)
  works out each open ticket's SLA again at once.
- New: SLA breach alerts. Once a minute the worker notifies the assignee and the
  Supervisors of the ticket's team when a ticket's SLA clock runs out: notification
  `kind: "sla_breach"`, text "SLA breached on T-1001 (first reply overdue): <subject>".
  Once per clock (first reply, then resolution). Only when time runs out: a change that
  puts a due time in the past at once (shorter targets, new hours, a reopened old
  ticket) shows as breached but sends no alert. Tickets already overdue at upgrade are
  not alerted.
- New (Admin): `POST /email-addresses/{id}/forwarding-check` (202; 409 under a minute
  after the last): emails the address a one-time code from itself. When it comes back in,
  `forwarding_verified` turns true; it never makes a ticket. The inbound webhook answers
  `outcome: "verification"` for it.
- New (Admin): `POST /email-addresses/{id}/dns-check`: SPF (following include/redirect;
  checks the mail service's name when the server sets `CEDESK_MAIL_SPF_INCLUDE`), DKIM
  (at `dkim_selector`) and DMARC, each `{status: ok|missing|wrong|not_checked|error,
  record, note}`. At most about 15 seconds.
- Changed: email addresses carry `forwarding_verified`, `forwarding_verified_at`,
  `forwarding_check_sent_at`, `forwarding_check_email` (pending | sent | failed | null),
  `forwarding_check_error`, `forward_to`, `dkim_selector` and `dns` (the last check).
  `PATCH /email-addresses/{id}` takes `dkim_selector` ("" clears).

## 2026-11-11: Triage, card redaction and the team report (Phase 2, I1-I5, R1, R2, R6, W6)

- Changed: every new ticket and every customer reply is triaged by keywords (no AI):
  `topic` ("Refund / return", "Billing", "Delivery", "App problem", "General question"),
  `sentiment` (negative / neutral / positive) and `language` ("hi", "en"; null when it
  can't tell). These were null before unless Cevanos sent them. On a reply, topic and
  language read the customer's first message and their 20 newest; the mood is the newest
  message's, except that a mood Cevanos's AI sent (`conversation.classified`) is kept. Triage
  runs before the rules, so the default "Upset customer goes first" rule now works on
  every channel.
- Changed: card numbers (13-19 digits, groups split by one space or dash, Luhn) are removed
  before saving from customer messages, the subject, the stored email subject, text
  fields filled in on a new ticket, Cevanos's AI chat lines and handover reason, and CSAT
  comments:
  "[card number removed]", with the system line "1 card number removed from the
  customer's message". It can't be undone. Agent replies and notes are not touched.
- Changed: portal and web form subjects are made from the message after redaction.
- Changed: routing puts Hindi tickets (`language: "hi"`) first with agents who have the
  skill `hindi` (`PATCH /agents/{id}/routing {"skills": ["hindi"]}`), after the ticket
  type's skill. The line shows "skill hindi".
- New (Admin): `GET/PUT /triage-settings` `{topics: [{name, keywords}] | null,
  redact_cards}`. Each of the four topics once; `null` goes back to the built-in lists.
  `keywords_are_default`, `general_topic`, `updated_by_name` in the answer.
- New (Supervisor, Admin): `GET /reports/team?from&to&team_id` (default the last 30 days;
  times with a time zone; at most 366 days). `summary`: open and open_breaching (now),
  created, resolved, avg_first_response_minutes, avg_resolution_minutes,
  first_reply_sla_met_percent (+ `first_reply_sla_measured`), csat {ratings, average,
  happy_percent (4-5), by_score 5..1}. `teams[]` (with a "No team" row) and `agents[]`
  (active members except light agents: role, status now, open, resolved, average first
  response, CSAT). Imported tickets (`source` intercom, zendesk, freshdesk, gorgias,
  helpscout, hubspot, zoho, csv) are left out of the time metrics; their CSAT counts.
  Merged tickets are left out. 403 for agents, 404 unknown team, 422 bad period.

## 2026-11-11: Customer portal, CSAT, web form and help center (Phase 2, C2, P1-P6, S7)

- New (customer, no agent login): `POST /portal/{workspace}/code` `{email}` → always 202
  (unknown emails and workspaces too). Emails a 6-digit code that works 10 minutes; a
  new code replaces the last; at most 5 per hour per email. 403 with a message when the
  portal is limited to other email domains ("Only acme.com emails can open tickets here").
- New: `POST /portal/{workspace}/session` `{email, code}` → `{token, expires_at, customer}`
  (7 days). 401 for a wrong, used or expired code (5 wrong tries burn it). The customer's
  contact is made on first sign-in. `GET /portal/me`, `POST /portal/sign-out`.
- Portal tokens work only on `/portal/...` routes, and agent tokens never work there.
- New: `GET /portal/ticket-types` (with their fields), `GET /portal/tickets` (mine, newest
  first, cursor paging), `POST /portal/tickets` `{message, type_id?, fields?}` → 201 (channel
  `portal`; subject = the first 60 characters; rules, routing and SLA run; 429 over 10 new
  tickets an hour), `GET /portal/tickets/{id}`, `POST /portal/tickets/{id}/messages`
  `{body}` → 201 (a reply on a resolved ticket reopens it, except a plain thank-you),
  `GET /portal/attachments/{id}` (a download link, only for files on visible messages).
- Customers see only customer, agent and AI messages (`author`: "You", "Acme assistant",
  "Neha · Acme Support"), never notes or system lines, and `status_label` ("Waiting on you"
  for pending). Another customer's ticket is 404.
- New (Admin): `GET / PUT /portal-settings` `{allowed_domains, csat_survey}` (empty
  domains = anyone; `csat_survey`, default true, emails the survey on resolve).
- New CSAT (P5): when a ticket is resolved the worker emails a 1-5 survey (not for Cevanos
  chats or merged tickets; once per resolve). The links open `<portal_url>/rate?score=N#token=…`
  (new setting `CEDESK_PORTAL_URL`, empty = `CEDESK_APP_URL`); the page calls
  `GET /public/csat/{token}` and `POST /public/csat/{token}` `{score, comment?}` (no
  sign-in; 410 bad or expired link after 30 days; 409 if the ticket was reopened).
  In the portal: `POST /portal/tickets/{id}/csat` (409 until resolved), and portal tickets
  carry `csat`. Rating again replaces it. Agents get a line "Customer rated 4/5: …".
- Changed: `GET /tickets/{id}` has `csat` (`{score, comment, source, rated_at}` or null),
  and `contact` has `csat_average` and `csat_count`.
- New web form (C2, no sign-in): `GET /public/{workspace}/form` (types and fields; 404
  while it's off) and `POST /public/{workspace}/form` `{name, email, message, type_id?,
  fields?, website}` → 202. Makes a `web` ticket with `source: "web_form"` (rules,
  routing, SLA run); agent replies on it are emailed like email tickets. `website` is a
  honeypot: send it empty (filled: 202, nothing made). 429 over 10 posts per IP per 10
  minutes (`CEDESK_FORM_LIMIT`) or 5 an hour per email. The Admin turns it on:
  `web_form` in `/portal-settings` (off by default).
- New help center (P6). Agents: `GET /article-categories`, `GET /articles?q&status&category_id`,
  `GET /articles/{id}` (drafts too, with `helpful_count`/`not_helpful_count`); Admin:
  `POST/PATCH/DELETE /article-categories[/{id}]` (deleting keeps its articles, with no
  category), `POST /articles`, `PATCH/DELETE /articles/{id}` (`status` draft/published; body
  is Markdown). Public, no sign-in: `GET /public/{workspace}/articles?q&category_id` (published
  only; search matches every word, the last as a prefix, best first, top 20),
  `GET /public/{workspace}/articles/{id}`, `POST /public/{workspace}/articles/{id}/vote`
  `{helpful, visitor}` → 204 (one vote per visitor id, changeable; 429 over 60 per IP per
  10 minutes).
- New: ticket types have `for_customers` (default true; `POST/PATCH /ticket-types`). false
  hides a type from `GET /portal/ticket-types` and the web form, and they refuse it (422).
- New: when an agent replies on a `portal` ticket, the worker emails the customer "New
  reply on your request [T-1001] …" with a link to `<portal_url>/<workspace slug>/tickets/<id>`
  and no message text. At most one per ticket in 15 minutes.
- With no support address and no `CEDESK_MAIL_FROM_ADDRESS`, the survey and the portal
  reply email are skipped with a warning in the worker log (not failed events).
- CSAT: changing a rating adds "Customer changed the rating to n/5"; sending the same
  rating again adds no line.
- Limits: the CSAT link routes and the public help center reads have their own per-IP
  limit (`CEDESK_PUBLIC_LIMIT`, 120 per 10 minutes; 429), apart from sign-in.
- Fixed: CORS now allows the `Idempotency-Key` request header and exposes
  `Idempotent-Replayed`. Before, a browser on another address could not send the key.

## 2026-11-10: Cevanos connector (Phase 1, C4-C7, W8 on handover)

- New (Admin): `GET / PUT / DELETE /cevanos/connection` and `POST /cevanos/connection/check`.
  The API key and webhook secret are write-only (encrypted at rest; only `api_key_hint`,
  the last 4 characters, comes back). `team_id`: the team handovers go to;
  `close_on_resolve`: resolving a ticket closes the chat. `connected: false` means the
  Cevanos features are hidden.
- New: `POST /cevanos/events/{workspace_id}` for Cevanos's signed webhooks (not for the
  frontend). A `conversation.escalated` becomes a `chat` ticket with the chat copied in
  (message kinds `customer`, `ai`, and `agent` for a person in Cevanos), `source:
  "cevanos"`, `handover` (reason, channel, `order_id` when the customer wrote `#1234`) and
  `accepted: false`. Rules run and routing assigns it (W8).
- New: `POST /tickets/{id}/accept` (agents and up; `Idempotency-Key`). Assigns it to the
  caller, `accepted: true`, a line "Chat accepted by …", and the chat is taken over in
  Cevanos. 409 if the ticket isn't waiting.
- Changed: a `reply` on a ticket with `accepted: false` is now **409** (notes are allowed).
  Before, only macros checked it. A reply with files on a Cevanos chat is 422.
- New: `POST /tickets/from-conversation/{conversation_id}` → 201 turns a Cevanos chat into
  a ticket (409 if it has one, 404 if Cevanos has no such chat for the key).
- Replies on a Cevanos chat reach the customer through the worker; new customer messages
  come in every few seconds. The chat's end and reopening are lines on the ticket.
- New error code `Unavailable` (503): Cevanos could not be reached; try again.
- New outbox event `handover.accepted` (`{"by": member id}`).

## 2026-11-10: Phase 1 review fixes

- `POST /tickets/{id}/macros/{macro_id}` accepts `Idempotency-Key` (a macro can send a
  reply): a repeat runs nothing again and returns the ticket, with `Idempotent-Replayed: true`.
- New (Admin): `GET /email/failed` lists emails that failed every retry (newest first,
  cursor paging); `POST /email/{id}/retry` → 204 puts one back in the queue, and its ticket
  gets a line. Account emails (password reset) can't be resent: `can_retry: false`, 404.
- The worker fills the SLA of tickets with none stored (e.g. from before 0019) when it
  starts, so `sort=sla` is right without running `cedesk sla-refresh` by hand.

## 2026-11-10: virus scan (Phase 1, T18)

- With `CEDESK_SCAN_BACKEND=clamd` the worker checks every stored file with ClamAV.
  `scan_status` becomes `clean`, `infected`, or the new `scan_failed` (ClamAV could not
  check it, e.g. too big for it). Infected files' bytes are deleted and a system line on
  the ticket names the virus.
- With scanning on, `GET /attachments/{id}` is 409 until the file is `clean` (and always
  for `infected` / `scan_failed`); emails wait for their files to be checked.
  Sending a blocked file in a message is 422.
- Scanning off (the default): no change, files stay `not_scanned` and download at once.
- `CEDESK_CLAMD_MAX_BYTES` (default 100 MB, clamd's own default limit): a bigger file is
  `scan_failed` at once instead of being sent (checked against a real ClamAV 1.4).

## 2026-11-10: Idempotency-Key and outbox delivery (Phase 1)

- `Idempotency-Key` header (optional) on `POST /tickets`, `POST /tickets/{id}/messages` and
  `POST /tickets/{id}/attachments`: 1–255 printable characters, per member, kept 24 hours.
  A repeat returns what the first request made (same status, header
  `Idempotent-Replayed: true`), also when the repeats arrive at the same moment. The same
  key with a different request is 422. A request that failed doesn't use up its key.
- The worker now delivers outbox events after each change commits (one ticket's events in
  order; retries at 1 min, 5 min, 30 min, 2 h, 12 h). Handlers: none yet (the Cevanos
  connector is next; webhooks in Phase 3), so events are marked delivered.
- New (Admin): `GET /outbox/failed` lists events that failed every retry, with the error;
  `POST /outbox/{id}/retry` → 204 tries one again now (404 if it isn't failed).

## 2026-11-10: files on replies, notes and customer emails (Phase 1, T18)

- `POST /tickets/{id}/messages` takes `attachment_ids` (up to 10): files uploaded to the
  ticket first with `POST /tickets/{id}/attachments`. Only your own files, not sent before
  and not infected (422 otherwise). With files, `body` may be empty.
- Every message (ticket page, `GET /tickets/{id}/messages`, the answer to a new message)
  has `attachments: [{id, name, size, mime, scan_status}]`. `GET /attachments/{id}` gives
  the download link as before.
- On email tickets: a reply's files are sent as email attachments (at most 18 MB together,
  422 above). Files in a customer's email are kept on their message (each up to the upload
  limit, at most 20); the rest are named in a system line.
- `hd_message.body` may now be empty (migration 0020), for a message that is only files.

## 2026-11-10: SLA on tickets (Phase 1, W9, W13, T9)

- Every ticket (list, detail, customer's tickets) has `sla`: `policy`, `current`
  (`first_reply` until the first agent reply, then `resolve`), `state` (`on_track`,
  `close` under 25% left, `breached`, `met`), `paused` (outside business hours or a
  holiday; Pending does not pause), and both clocks with `target_minutes`, `due_at`,
  `stopped_at`, `state`, `minutes_left` (business minutes, negative once overdue).
- New sort: `GET /tickets?sort=sla`: open and pending by due time, soonest (or most
  overdue) first; resolved after, newest first.
- New: `GET /sla` (anyone signed in): targets per priority with a `reads_as` sentence,
  policies in order, calendar and holidays. Until an Admin changes them these are the
  defaults: Urgent 15 min / 4 h, High 1 h / 8 h, Medium 4 h / 24 h, Low 8 h / 72 h;
  policies VIP customers (30 min / 4 h), Live chat & messaging (10 min first reply),
  Default; Mon–Sat 9:00–19:00 Asia/Kolkata.
- New: `PUT /sla/targets` (Admin) `{targets: [{priority, first_reply_minutes,
  resolve_minutes}]}`: only the priorities sent change; 1 to 43200 minutes; 422 if the
  first reply is due after the resolution or a priority is repeated. Open tickets follow
  the new targets at once.
- New outbox event `contact.updated` `{contact: {id, name, email, vip}, changes}` when a
  customer's name or VIP flag changes (no ticket in it). A VIP change moves the SLA of
  the customer's open tickets.
- Server: `cedesk sla-refresh` once after the upgrade, so tickets from before it sort by
  their real due time.

## 2026-11-10: forgot password (Phase 1, A3)

- New: `POST /auth/forgot-password` `{workspace, email}` → always 202 (unknown workspace or
  email, inactive member and the hourly cap all look the same). An active member gets an
  email with a link `<CEDESK_APP_URL>/reset-password#token=...` valid for 30 minutes; at
  most 3 per hour per member. Sent from the workspace's default support address, else the
  server's `CEDESK_MAIL_FROM_ADDRESS`; with neither, nothing is sent.
- New: `POST /auth/reset-password` `{token, new_password}` → 204: new password, account
  unlocked, every session ended, all the member's links removed. Link invalid, used or
  expired → 410; password not allowed → 422 (the link still works).
- Both share the sign-in limit (429 with `Retry-After`).
- The reset email's text is wiped from the email queue once it is sent.

## 2026-11-10: email in (Phase 1, C8)

- Customers' emails to a support address now create tickets by themselves (`channel:
  "email"`, `source: "email"`, `source_id` = the email's Message-ID), with the contact made
  from the sender. The address they wrote to is recorded, so the default "billing@" rule
  works; rules and auto-assignment run as for any new ticket. The first system line is
  "Ticket created by <name> (email)".
- An email that answers a ticket (In-Reply-To / References match one of its messages, or
  the subject has its `[T-1001]` label and the sender is its customer) is added to that
  ticket as a customer message, with reopen, thank-you and reply rules as before. Quoted
  earlier messages ("On ... wrote:", "> ...") are cut off. Someone in CC who replies is
  shown by their own name (`author_name`). A merged ticket passes it to the ticket it was
  merged into.
- Customer messages from email carry `email`: `{message_id, from, to, cc, subject,
  in_reply_to, references}`; an agent reply then threads to the customer's latest email
  and comes from the address they wrote to.
- Ignored: a second delivery of the same email, auto-replies / bounces / mailing lists,
  emails from our own support addresses, and emails to no support address.
- New (for mail services, not the frontend): `POST /inbound/email` with a token; 404 when
  the server has no token set. See `deploy/README.md`.

## 2026-11-10: email out (Phase 1, C9)

Support email addresses (Admin):
- New: `GET /email-addresses` (default first), `POST /email-addresses` `{address, name,
  signature?, is_default?}` → 201, `PATCH /email-addresses/{id}` `{name?, signature?,
  is_default: true?}`, `DELETE /email-addresses/{id}` → 204,
  `POST /email-addresses/{id}/test` → 202 `{sent_to}` (emails the Admin). Others 403.
- The first address is the default; making another the default moves it; deleting the
  default hands it to the oldest remaining one. `is_default: false` → 422.
- An address is stored lower-case and belongs to one workspace only: in use anywhere → 409.
  Not an address → 422. The address itself can't be changed: add a new one, delete the old.
- `signature` (max 2,000) is added under every reply from that address, after "-- ".
  Placeholders such as `{{agent.name}}` are filled.

Replies on email tickets (`channel: "email"`), including a macro's reply step:
- Queued in the same transaction as the reply, then sent by the new `cedesk worker`.
- From: the address the customer wrote to (if it is one of ours), else the default.
  To: the customer. CC: from the customer's first email with a CC, without our addresses
  or the customer. Subject: `Re: <subject> [T-1001]`. `Message-ID`, `In-Reply-To` and
  `References` keep it in the customer's thread.
- Messages have a new field `delivery`: `pending` (queued or retrying), `sent`, `failed`,
  or `null` (not an emailed reply). A reply's `email` now holds the headers we sent.
- No support address yet: the reply is saved, not emailed, and the ticket gets the line
  "Not emailed: add a support email address in Settings first."
- The worker retries after 1, 5, 15, 60 and 240 minutes, then gives up; a refused address
  or a bad mail-server sign-in gives up at once. Giving up writes the line "Email to
  <address> could not be sent: <reason>" and `delivery` becomes `failed`.
- Notes and replies on other channels are never emailed.

## 2026-11-10: rules, customer replies and macros (Phase 2)

Rules (md W15, W16):
- New (Admin): `GET /rules` (run order), `POST /rules` `{name, enabled?, event,
  conditions, actions}` → 201 (goes last), `PATCH /rules/{id}` (any of those),
  `PUT /rules/order` `{ids}` (every rule id once), `DELETE /rules/{id}` → 204. Others 403.
- `event`: `created` (a new ticket, before auto-assignment) or `customer_replied` (the
  customer wrote on an Open or Pending ticket). Agent edits never run rules.
- Conditions (all must match): `text_contains_any` (any case; on a new ticket the subject
  and first message, on a customer reply only that new message), `channel_in`, `to_address_contains`, `status_in`, `sentiment_in`. Actions (in
  order): `set_type` (`only_if_empty`), `set_team`, `set_priority` (`keep_urgent`),
  `set_status`, `add_tag`. Shapes are in `openapi.json`. Bad JSON → 422; a name in use → 409.
- Every matching rule runs, in order; later rules see earlier changes. Each writes the
  ticket line "Rule applied: <name> → Type Refund · Team Billing · Priority High",
  listing only what actually changed; a rule that changes nothing writes no line. The
  new ticket's `ticket.created` event carries the state after the rules.
- `problems` on each rule lists what to fix (e.g. "Its team was deleted."); the rest of
  that rule still runs.
- New workspaces get the mock's six rules (refund, tracking, billing@, errors, reopen on
  reply, upset customer).

Customer replies (md 6.4, W16, W17):
- On a Resolved ticket, a reply that is only a thank-you ("thanks", "thank you so much",
  "thanks a lot", "ty", "ok thanks", "dhanyavaad", "shukriya", "🙏", ...) keeps it resolved: line "Thank-you detected · ticket stays
  resolved", nobody is notified. Any other reply reopens it (`reopen_count` + 1), line
  "Customer replied · ticket reopened".
- On Open or Pending, the `customer_replied` rules run (the default turns Pending into Open).
- The assignee gets a notification of the new kind `customer_reply`:
  "<customer> replied on T-1001: <subject>". If a reply rule moves the ticket to another
  team, the new assignee gets one `assigned` notification ("<customer> replied on T-1001,
  and it was auto-assigned to you: ..."); if nobody in that team is free, the previous
  assignee gets the `customer_reply` one.
- The same channel message (same `channel_message_id`, 1-200 characters, on a ticket) is
  saved once; a retried delivery changes nothing.
- Real customer replies come from the Cevanos connector, email and the portal (later).
  For testing now: `POST /tickets/{id}/simulate-customer-reply` `{body}` (Admin; 404 when
  the server runs with `CEDESK_ENV=production`).

Macros (md W18):
- New: `GET /macros` (everyone signed in, menu order). Admin: `POST /macros` `{name,
  steps}`, `PATCH /macros/{id}`, `PUT /macros/order` `{ids}`, `DELETE /macros/{id}`.
- Steps (in order): `reply` (placeholders filled when it runs), `note`, `set_status`,
  `set_priority`, `set_team` (re-routes the ticket like a team change), `add_tag`. At most
  one reply and one note; 1–20 steps.
- New: `POST /tickets/{id}/macros/{macro_id}` (optional `If-Match`) → the ticket with a
  new `ETag`. One transaction: if a step is refused, nothing is saved. Light agents 403;
  an unaccepted handover 409 "Accept the handover first."; a stale `If-Match` 409. The
  ticket gets one line: 'Macro “Refund approved” run by Neha: Reply sent · Tag refund ·
  Priority Low · Note added · Status Resolved' (only what actually changed).
- New workspaces get the mock's three: Refund approved, Ask for a photo, Escalate to Tech.

Existing workspaces get the default rules and macros with
`cedesk seed-workflow --workspace <address>`. Each default is given once: one an Admin
deleted or renamed never comes back. A default whose team or type is missing is left out
and added on a later run once it exists.

## 2026-11-10: saved replies (Phase 2)

- New: `GET /saved-replies` (everyone signed in), sorted by shortcut. `?q=ref` (or `/ref`)
  keeps the ones whose shortcut starts with it, for the `/` list in the reply box.
- New (Admin): `POST /saved-replies` `{shortcut, body}` → 201, `PATCH /saved-replies/{id}`
  `{shortcut?, body?}`, `DELETE /saved-replies/{id}` → 204. Others get 403.
- A shortcut is 1–32 letters, digits, `-` or `_`; it is stored lower-case without the
  slash, so `/Refund` and `refund` are the same. A taken shortcut → 409 `Conflict`. The
  body is up to 10,000 characters; placeholders such as `{{customer.first_name}}` are
  filled when the reply is sent (as for any reply), not when it is listed.
- `source` on each reply: `default` (came with the workspace), `manual`, and later
  `calendly` or an import source.
- New workspaces get the mock's four: `/refund`, `/shipping`, `/photo`, `/thanks`. An
  existing workspace gets them with `cedesk seed-workflow --workspace <address>`, which
  keeps any reply already using one of those shortcuts.

## 2026-11-10: ready for a shared server

- Sign-in and `POST /me/password` allow 20 attempts per 5 minutes per client address
  (settings `CEDESK_SIGN_IN_LIMIT`, `CEDESK_SIGN_IN_WINDOW_SECONDS`). Above that: 429,
  code `TooManyAttempts`, with a `Retry-After` header in seconds. This is on top of the
  per-account lockout.
- Browsers: pages from the sites in `CEDESK_CORS_ORIGINS` may call the API. Allowed
  request headers: `Authorization`, `Content-Type`, `If-Match`, `X-Request-ID`; readable
  response headers: `ETag`, `X-Request-ID`, `Retry-After`.

## 2026-11-10: change my password, Admin password reset

- New: `POST /me/password` with `{current_password, new_password}` → 204. Ends the
  member's other sessions; the one that made the change stays signed in. 422 when the
  current password is not right, the new one is not 10–128 characters or equals the
  current one. A wrong current password counts as a failed sign-in: after 10 the account
  is locked for 15 minutes (403 here, 401 on sign-in). 409 if the password was changed
  elsewhere at the same moment.
- New: `POST /members/{id}/password` with `{new_password}` → 204 (Admin). Signs the
  member out everywhere and unlocks a locked account. 403 for your own account (use
  `/me/password`), 404 for an unknown member.

## 2026-11-09: new agents start Offline

- A member added from now on starts with agent status `offline` and gets no tickets
  until they set `available` (`PUT /me/status`) or an Admin does
  (`PATCH /agents/{id}/routing`). Members who existed before keep `available`.
- Moving a resolved ticket to another team keeps its assignee; it is no longer routed.
- Confirmed as final: routes under `/api/v1`; errors as
  `{"error": {code, message, details?}}`.

## 2026-11-09: ticket attachments

- New: `POST /tickets/{id}/attachments?name=...` with the file itself as the body and its
  type in `Content-Type` (not a form). 413 above the limit (25 MB by default), 422 for an
  empty file or a form upload.
- New: `GET /tickets/{id}/attachments` (cursor pages, newest first).
- New: `GET /attachments/{id}` returns `{url, expires_at, attachment}`: a link that opens
  the file without signing in for 5 minutes (configurable). 409 if the virus scan marked
  the file infected.
- New: `GET /files/{token}`, the download behind that link when files are on local disk.
  404 for a changed link, 410 for an expired one. Always downloads (`attachment`), never
  opens in the browser.

## 2026-11-08: search, list speed, ticket columns, outbox, logs

- Tickets (detail and list rows) gain `accepted`, `topic`, `sentiment`, `language`,
  `source`, `parent_id`, `merged_into_id` and `child_count`. The detail also has
  `conversation_id`, `handover` and `source_id`. The handover, triage and import code fill
  them; agents can't set them yet.
- Messages gain `email` (from, to, cc, message_id) and `channel_message_id`, both null
  for now.
- `q` on `GET /tickets` also matches field values and tags.
- Every response carries `X-Request-ID`. A caller's own id is reused when it looks like
  an id (8–64 characters from `A-Z a-z 0-9 . _ -`).
- Creating a ticket for a source record that already has one returns 409.

## 2026-11-08: lists and concurrent edits (PR #3)

- Cursor pages: `cursor` / `next_cursor`, `limit` 1–200 (default 50), on tickets, ticket
  messages, notifications and members. Offset paging removed.
- `sort` on `GET /tickets`: `priority` (default), `newest`, `oldest`, `updated`.
- `ETag` on ticket responses; `If-Match` on `PATCH /tickets/{id}` and
  `POST /tickets/{id}/resolve` returns 409 when the ticket changed.
- New: `POST /tickets/{id}/resolve`, `GET /tickets/{id}/messages`,
  `GET /contacts/{id}/tickets`, `PATCH /contacts/{id}/profile`.
- `GET /tickets/{id}` shows the latest 50 messages with `older_messages_cursor`.

## 2026-11-08: hardening (PR #2)

- Every error is `{"error": {"code", "message", "details"?}}`.
- New: `GET/PUT /routing-defaults` (workspace capacity per channel). Team limit 1–50.

## 2026-11-06: first version (PR #1)

- Sign-in and members, tickets, ticket types and fields, teams, notes, replies,
  @mentions, notifications, agent status and routing.
