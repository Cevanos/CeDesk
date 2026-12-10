# Request: email providers (screens for the front end)

For the front-end developer. The API is done and tested (email provider plan, phases 1-5
and 7); this is the screens. Fields: `docs/api/openapi.json`; the "2026-12-03: Email
providers" entries in `docs/api/CHANGELOG.md`. Regenerate `src/lib/api/schema.d.ts`. All
routes are under `/api/v1`.

- **Who:** Admins only (`settings` permission). Others get 403. Show the menu entry only to them.
- **Server switch:** when the server has providers off, every `/email-providers` route answers
  404. Then hide the Providers tab entirely: check by calling `GET /email-providers/catalog`
  once.
- **Errors:** they carry a sentence in `error.message`. Show it as it is.
- **Secrets:** passwords, keys and tokens are never returned. Show only `secret_hint` /
  `inbound_secret_hint` (last 4 characters) as `••••abcd`.

What it does, for context: a workspace sends (and optionally receives) its support email
through its own Amazon SES, Zoho Mail, SendGrid, Mailgun, Postmark or any SMTP server,
instead of the server's own sender. An email for a provider only ever goes through that
provider: when it can't, the email fails visibly. It never goes another way.

## 1. Providers list (new tab: Settings › Email › Providers)

- `GET /email-providers` → `ProviderOut[]`, the default first.
- One card per provider:
  - `name`, and the kind's label from the catalog
  - a **Default** badge (`is_default`) and an **Off** badge (`enabled: false`)
  - a status pill (section 6)
  - `address_count` ("Used by 3 addresses")
  - `last_sent_at`, `last_received_at` ("Last sent 5 min ago")
- Card actions: **Test**, **Edit**, **Make default** / **Remove default**, **Turn off** / **Turn on**, **Delete**.
- Button **Add provider** opens the wizard (section 2). Hide it at 10 providers: create then
  answers 409.
- Empty state: "Your emails go out through CeDesk's own mail service. Add a provider to send
  from your own Amazon SES, Zoho, SendGrid, Mailgun, Postmark or SMTP server."

## 2. Add-provider wizard

`GET /email-providers/catalog` → one entry per kind the server offers. Each entry has:

- `kind`, `label`
- `inbound_modes[]`: the email-in choices this kind allows
- `smtp_ports[]`, `regions[]`, `receiving_regions[]`, `data_centres[]`: only the lists this
  kind uses
- `note`: show it as help text on the kind's form

Build the forms from the catalog; don't hard-code the kinds.

**Step 1: choose a kind.** Show cards in this order: Amazon SES, Zoho Mail, SendGrid,
Mailgun, Postmark, Other SMTP server.

**Step 2: sending settings.** `POST /email-providers` with
`{kind, name, config, secret, inbound_mode, inbound_config, inbound_secret, is_default}` →
201 `ProviderOut`. The fields of `config` and `secret` per kind:

| Kind | `config` fields | `secret` |
|---|---|---|
| `ses` | `region` (select from `regions`); `auth`: `role` (recommended) or `keys`. Role: `role_arn`. Keys: `access_key_id`. Optional `configuration_set`. | Keys only: secret access key |
| `zoho` | `mailbox` (email); `account`: `organization` (paid) or `personal`; `data_centre` (select from `data_centres`). Optional: `host`, `port` (465/587). | Mailbox password (app-specific with 2FA) |
| `sendgrid` | Optional `port` (587/465/2525) | API key (starts `SG.`) |
| `mailgun` | `domain`; `region`: `us` or `eu` | API key or domain sending key |
| `postmark` | `message_stream` (default `outbound`); optional `port` (587/2525) | Server API token (not the account token) |
| `smtp` | `host`, `port` (select from `smtp_ports`), `security` (`ssl` for 465, else `starttls`), `username` | Password (Gmail: app password) |

- **SES with role:** after saving, show `config.external_id`, with copy buttons and the text
  "Add this external id to the role's trust policy in AWS, then Test."
- **Smtp kind:** if the host is a Microsoft 365 one, the API answers 422 with a sentence
  pointing to "Connect Microsoft 365". Show it, with a link to the address's Microsoft
  connect.

**Step 3: email in (optional).** A radio group built from the kind's `inbound_modes`:

| Mode | Label | Extra fields |
|---|---|---|
| `forward` | "Forward to CeDesk (as now)" | none |
| `imap` | "CeDesk reads the mailbox (IMAP)" | `smtp` kind: `inbound_config` `{host, port: 993, username, folder: "INBOX"}` + `inbound_secret`. Zoho: nothing (same password). |
| `webhook` | "The provider sends it to CeDesk" | see below |
| `none` | "Send only" | none |

Extra fields for `webhook` mode, and for delivery events:

| Kind | Fields |
|---|---|
| `ses` | `inbound_config.topic_arn` (the receipt rule's SNS topic). Optional: `events_topic_arn`. Show `receiving_regions`: SES receives only there. |
| `sendgrid` | `inbound_config.parse_key` (Inbound Parse security policy public key, needed for webhook). Optional: `events_key` (Event Webhook verification key). |
| `mailgun` | `inbound_secret` = the HTTP webhook signing key. Needed for webhook; also asked in other modes, because delivery events use it. |
| `postmark` | `inbound_secret` = a password the Admin chooses (16+ characters, no colon). Offer a **Generate** button (random 24 characters) with copy. |

**Step 4: connect it at the provider.** Shown after saving (also on the Edit page):

- **Email-in address:** `webhook_url`. **Events address:** `events_url` (both may be null when the server has no public URL).
- Copy buttons and short instructions per kind:
  - SES: "Subscribe your SNS topic(s) to this address (HTTPS)."
  - SendGrid: "Inbound Parse URL; tick POST the raw, full MIME message. Event Webhook: the events address."
  - Mailgun: "Create a Route that forwards to the email-in address. Add the events address as a webhook."
  - Postmark: "Use the addresses with your password: `https://postmark:PASSWORD@…`". Build the
    full URL for them: insert `postmark:<password>@` after `https://` while they still have
    the password on screen. Afterwards it can't be shown again.

**Step 5: Test.** Section 3, automatically once saved.

**Step 6: where it applies.** Two choices:
- **Make default:** `PATCH` `{is_default: true}`. All addresses without their own choice use it.
- **Choose addresses:** section 5.

## 3. Test

- `POST /email-providers/{id}/test` → `{ok, code, message, provider}`.
- Show a spinner (up to about 30 s). Then:
  - ok: a green "Connected".
  - otherwise: a red box with `message`, and the `code` as small text.
- Update the card from `provider`.
- 409 if tested less than 10 seconds ago: show the sentence.
- The test sends nothing. Link "Send a real test email" to the support address's existing
  **Send test email**.

What the test learned is in `provider.capabilities`. Show it:

| Kind | `capabilities` | Show |
|---|---|---|
| `ses` | `sandbox`, `sending_enabled`, `max_24_hour_send`, `max_send_rate`, `sent_last_24_hours`, `identities: {domain: {verified, dkim, mail_from}}` | A yellow banner if `sandbox`: "Sandbox: only sends to verified addresses. Ask AWS for production access." Quota "1,234 of 50,000 today". A per-domain table: verified ✓/✗, DKIM status. |
| `zoho` | `aliases_needed[]` | If not empty: "These support addresses must be aliases of the mailbox in Zoho, or their emails are refused:", then the list. |
| `mailgun` | `domain_checked`, `domain_state`, `sandbox` | If `sandbox`: "Sandbox domain: only sends to authorized recipients." If `domain_checked` is false: "The key can't read the domain; sending will show any problem." |
| `smtp`, `zoho` with IMAP | `imap: true/false` | "Mailbox reading: OK / failed" |

## 4. Edit, turn off, default, delete

- **Edit:** `PATCH /email-providers/{id}` with only the changed fields.
  - Secret fields stay empty, with "Leave empty to keep ••••abcd".
  - The kind can't change.
  - Changing how it connects makes it `unverified`: offer **Test** right away.
- **Turn off / on:** `PATCH {enabled}`. Explain: "Off: its emails wait and then fail; none is
  sent another way. Email in and delivery events still arrive."
- **Remove default, or turn off the default** while addresses use it: the API answers 409.
  Show a confirm dialog: "N addresses will go back to CeDesk's own mail service." On
  confirm, send the same `PATCH` with `move_to_server: true`.
- **Delete:** `DELETE /email-providers/{id}`.
  - 409 when addresses chose it or emails are waiting for it: show the sentence.
  - For the default with addresses: confirm, then `?move_to_server=true`.

## 5. On support addresses (Settings › Email › Addresses)

New fields on each address:

- `provider_id`: the address's own choice; null means the default.
- `sends_through`: `server`, `provider` or `microsoft`.
- `effective_provider_id`: the provider it actually uses.

- On each address card, a line "Sends through: **Amazon SES Mumbai**" (or "CeDesk's mail
  service", or "Microsoft 365").
- A select **Send through**: "Workspace default (…)", then each provider.
  `PUT /email-addresses/{id}/provider` `{provider_id | null}`.
- Hide the select when `sends_through` is `microsoft` (the API answers 409).

## 6. Status and health

- **Status pill** (`status`): `active` green "Connected", `unverified` grey "Not tested",
  `error` red "Needs attention". With `error`, show `status_message` on the card.
- **Health banner** at the top of Settings › Email, and on the inbox for Admins: when any
  provider has `status: error`. "Amazon SES Mumbai needs attention: <status_message>",
  linking to the provider.
- `status_code` values that need the Admin:
  - `auth_failed`, `sender_not_verified`, `account_paused`, `config_invalid`
  - `cannot_open_secret`: show "Enter the password/key again", opening Edit on the secret field
  - `imap_disabled`, `inbound_not_raw`

## 7. Failed emails (existing page: additions)

`GET /email/failed` rows now also have:

- `via`: `smtp`, `microsoft` or `provider`
- `provider_id`
- `error_code`

Additions to the page:

- A column/badge with the provider's name (look it up from the providers list), and
  `error_code` as a small tag next to `last_error`.
- A filter by provider.
- **Send all again** for a provider. `POST /email/failed/retry` `{provider_id, reroute}` →
  `{count, rerouted, more}`.
  - Offer a checkbox "Through the provider each address uses now" (`reroute: true`). Use it
    when the Admin moved addresses to another provider.
  - Toast: "12 emails queued again (3 through another provider)".
  - If `more`: "More are left", with a button that calls it again.
- The single **Retry** stays as is.

## 8. Error codes: copy

The API's `message` / `status_message` already holds the sentence; use these as short
labels (tags, filters).

| Code | Label |
|---|---|
| `auth_failed` | Sign-in refused |
| `sender_not_verified` | Sender not verified |
| `recipient_rejected` | Recipient refused |
| `suppressed` | Address suppressed |
| `too_large` | Too large |
| `attachment_blocked` | File type refused |
| `rate_limited` | Slowed down (retrying) |
| `quota_exceeded` | Quota used up (retrying) |
| `account_paused` | Account paused |
| `sandbox` | Sandbox account |
| `provider_unavailable` | Provider unavailable (retrying) |
| `timeout` | Timed out (retrying) |
| `config_invalid` | Settings wrong |
| `provider_disabled` | Provider turned off |
| `providers_off` | Providers off on server |
| `cannot_open_secret` | Re-enter password |
| `imap_disabled` | IMAP off in mailbox |
| `inbound_not_raw` | Email-in set up wrong |

## 9. Audit log

New actions (show them like the others):

- `provider_added`, `provider_changed`, `provider_deleted`, `provider_tested`
- `address_provider_set`, `email_provider_failed_retried`
- `provider_email_too_large`, `provider_email_not_raw` (by the server)

## 10. Accessibility and safety

- **Secret inputs:** `type="password"`, a show/hide toggle, `autocomplete="off"`. Never put
  secrets in URLs, local storage or logs.
- **Accessibility:**
  - Every field has a label; help text is linked with `aria-describedby`.
  - Status pills have text, not only colour.
  - The wizard can be completed with the keyboard, and focus moves to each step's heading.

## 11. Not in this request

- Webhook routes under `/inbound/providers/...` are for the providers, not the app.
- Campaigns can't send from an address that uses a provider yet (the API refuses with a sentence).
