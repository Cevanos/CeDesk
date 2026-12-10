# Email providers: real-account test guide

What to check on staging with real accounts before email providers go live (email provider
plan, Phase 8). Mocked tests already pass; this proves what only the real providers can.

Turn providers on for the staging server first: `CEDESK_EMAIL_PROVIDERS_ENABLED=true` for
the API and the worker. Webhook addresses must be reachable over HTTPS from the internet.

## 1. Automatic check per provider (contract suite)

The suite sends one real email through each provider you give settings for. It reads that
email back from a test mailbox over IMAP and checks the Message-ID the recipient sees.

| Variable | For |
|---|---|
| `CEDESK_PROVIDER_CONTRACT=1` | turns the suite on |
| `CONTRACT_TO`, `CONTRACT_INBOX_HOST`, `CONTRACT_INBOX_USER`, `CONTRACT_INBOX_PASSWORD` | the mailbox that receives (for example Gmail: `imap.gmail.com`, an app password) |
| `CONTRACT_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_FROM` | Custom SMTP (for example Gmail) |
| `CONTRACT_SES_REGION`, `_KEY_ID`, `_SECRET`, `_FROM` | Amazon SES (access keys) |
| `CONTRACT_ZOHO_MAILBOX`, `_PASSWORD`, `_ACCOUNT` (organization or personal), `_DATA_CENTRE` | Zoho Mail |
| `CONTRACT_SENDGRID_KEY`, `_FROM` | SendGrid |
| `CONTRACT_MAILGUN_KEY`, `_DOMAIN`, `_REGION` (us or eu), `_FROM` | Mailgun |
| `CONTRACT_POSTMARK_TOKEN`, `_FROM`, `_STREAM` | Postmark |

```
CEDESK_PROVIDER_CONTRACT=1 CONTRACT_TO=... uv run pytest tests/contract -s
```

Providers without settings are skipped. Save the printed lines (receipt ids and the
Message-ID seen): they answer the open questions in section 3.

## 2. Through CeDesk, per provider

Do these in a staging workspace as an Admin, for each provider you have an account for.

| # | Step | Expected |
|---|---|---|
| 1 | Add the provider, then **Test** | Status `active`. A wrong password or key gives `auth_failed`. |
| 2 | Make it the default, reply to a ticket | Email arrives from the support address. Ticket shows it sent. |
| 3 | Answer that email from the customer's mailbox | The answer joins **the same ticket** (threading). |
| 4 | Set up email-in (forwarding, IMAP, or the provider's webhook), send a new email to the support address | A new ticket, in this workspace only. |
| 5 | Send to a bounce address (SES: `bounce@simulator.amazonses.com`; Postmark: `hardbounce@bounce-testing.postmarkapp.com`; others: a made-up address on a real domain) | The ticket says the reply didn't arrive. |
| 6 | Enter a wrong password, reply, wait for the retries | Email listed in **Failed emails** with `auth_failed`; provider status `error`. |
| 7 | Fix the password, then `POST /email/failed/retry` with the provider id | The emails are sent; each ticket has a line saying who sent them again. |
| 8 | Turn the provider off, send an email in | It still arrives (off stops sending only). |

## 3. Open questions only real accounts answer

| Provider | Check | Where it matters |
|---|---|---|
| Amazon SES | Recipient sees SES's own Message-ID (`<…@email.amazonses.com>`), which the receipt names | Threading (step 3) |
| SendGrid | The SMTP reply contains "queued as X"; events' `sg_message_id` starts with X; `smtp-id` is our Message-ID | Events find the email (step 5) |
| SendGrid | Inbound Parse "POST the raw, full MIME message" sends the field `email` | Email in (step 4) |
| Mailgun | Response `id` format; events' `message.headers.message-id` matches it | Events (step 5) |
| Mailgun | A domain sending key gets 403 on the domain check (test still passes) | Test (step 1) |
| Zoho Mail | Host for your data centre (`smtppro.zoho.eu`, ...); error text when IMAP is off gives `imap_disabled` | Steps 1 and 4 |
| Zoho Mail | A From that isn't an alias gives `sender_not_verified` | Step 2 with another address |
| Postmark | The recipient sees **our** Message-ID (`X-PM-KeepID`) | Threading (step 3) |
| Postmark | Events carry `Metadata.cedesk-message-id`; inbound posts include `RawEmail` | Steps 4 and 5 |
| Postmark | A new (unapproved) account's refusal text gives `sandbox` | Step 2 |

Report any mismatch with the printed ids; the fix is usually one line in the provider's
mapping.

## 4. Regression (no provider set up)

Run in a workspace with **no** provider: replies, password reset, forwarding check, Microsoft
365 connect (and its sending), campaigns, sign-up codes, Failed emails list and its single
retry. All must behave exactly as before.
