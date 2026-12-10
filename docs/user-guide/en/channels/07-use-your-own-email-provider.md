---
title: Send email through your own provider
slug: use-your-own-email-provider
topic: channels
order: 7
summary: Send your support email through Amazon SES, Zoho Mail, SendGrid, Mailgun, Postmark or your own SMTP server (such as Gmail with an app password), and receive it back the same way.
status: draft
updated: 2026-12-03
who: Admins
plan: All workspaces
routes:
  - GET /api/v1/email-providers/catalog
  - GET /api/v1/email-providers
  - POST /api/v1/email-providers
  - PATCH /api/v1/email-providers/{provider_id}
  - DELETE /api/v1/email-providers/{provider_id}
  - POST /api/v1/email-providers/{provider_id}/test
  - PUT /api/v1/email-addresses/{address_id}/provider
  - POST /api/v1/inbound/providers/{provider_id}/sns
  - POST /api/v1/inbound/providers/{provider_id}/mime
  - POST /api/v1/inbound/providers/{provider_id}/events
  - POST /api/v1/email/failed/retry
settings:
  - CEDESK_EMAIL_PROVIDERS_ENABLED
related:
  - channels/support-email-addresses
  - channels/retry-failed-emails-and-events
---

By default CeDesk sends your replies with the server's own mail service. With your own provider, replies go out through your Amazon SES, Zoho Mail, SendGrid, Mailgun or Postmark account, or your own SMTP server, under your domain's reputation and limits.

> **Who can do this:** Admins. **Plan:** All workspaces. On a self-hosted server, the server must turn email providers on first.

## How it works

- You add a provider, test it, and either make it the **default** (every support address uses it) or choose it for one address.
- An email for a provider is only ever sent through that provider. If the provider can't send it, CeDesk tries again later and then lists it under **Failed emails**, with what to fix. It never sends it another way.
- Passwords and keys are stored encrypted. After saving, you only see their last 4 characters.
- To stop using the default provider while addresses rely on it, you confirm that they go back to the server's own sender. CeDesk never switches without asking.
- Turning a provider off stops sending through it. Email and delivery events it posts still come in, so nothing is lost. To stop those too, set email-in to none or delete the provider.
- If the provider reports that it bounced, dropped or rejected a reply (for example, because the address is on its suppression list), the ticket says the reply didn't arrive.
- An incoming email larger than the server accepts, or one a provider posts without its raw content (a setup step missed), is noted in the audit log, and the second also on the provider.
- Microsoft 365 doesn't accept passwords for SMTP or IMAP. For a Microsoft 365 mailbox, use **Connect Microsoft 365** on the address instead.

## Add Amazon SES

1. In Amazon SES, verify each domain you send from, and set up DKIM.
2. In CeDesk, add a provider of kind **Amazon SES** and pick the AWS region.
3. Choose how CeDesk signs in:
   - **IAM role** (recommended): CeDesk shows an external ID. Create a role in your AWS account that trusts CeDesk's AWS account with that external ID, and allows `ses:SendRawEmail`, `ses:GetAccount` and `ses:GetEmailIdentity`. If CeDesk also receives your email through SES, allow `s3:GetObject` on the bucket your receipt rule saves to (and `kms:Decrypt` if that bucket is encrypted with your own KMS key).
   - **Access keys**: an IAM user's access key ID and secret.
4. Select **Test**. The test shows whether your account is still in the SES sandbox, your sending quota, and whether each sender domain is verified.

> **Note:** A new SES account is in the sandbox: it can only send to addresses you verified in SES. Ask AWS for production access before you go live.

## Add another SMTP server (Gmail, Google Workspace, cPanel, ...)

1. Add a provider of kind **Other SMTP server** with the server name, port (465 or 587) and username.
2. Enter the password. For Gmail or Google Workspace, use an **app password** (it needs 2-Step Verification on the account).
3. Optional: to have CeDesk read the mailbox, choose **IMAP** as the way email comes in, with the IMAP server (port 993) and its password. CeDesk reads only the email that arrives after you connect it, and doesn't mark anything as read.
4. Select **Test**. CeDesk signs in to check the settings. It doesn't send anything.

## Add Zoho Mail

1. Add a provider of kind **Zoho Mail** with the mailbox address (for example `support@yourdomain.com`).
2. Choose the account type: **organization** (a paid plan, server `smtppro.zoho...`) or **personal** (personal accounts and free organization plans, server `smtp.zoho...`).
3. Pick your Zoho data centre. If yours isn't listed, type the SMTP server name shown in Zoho under **Settings > Mail Accounts**.
4. Enter the mailbox's password. If the account uses two-factor sign-in, create an **app-specific password** in Zoho and use that.
5. Optional: choose **IMAP** so that CeDesk reads the mailbox. Turn on IMAP access in Zoho first. The same password is used, so you don't enter a second one. IMAP isn't available on Zoho's free plan.
6. Select **Test**.

> **Note:** Zoho only sends from the mailbox's own address and its aliases. The test lists every support address that uses this provider but isn't the mailbox: add each one as an alias in Zoho. Zoho Mail isn't meant for bulk email, so campaigns can't use it.

## Add SendGrid

1. In SendGrid, authenticate your sending domain, and create an API key with **Mail Send** access.
2. In CeDesk, add a provider of kind **SendGrid** with that API key. CeDesk sends through SendGrid's SMTP relay, so your email arrives exactly as CeDesk wrote it.
3. Optional, to receive email through SendGrid:
   1. Point the MX record of a subdomain (for example `inbound.yourdomain.com`) to `mx.sendgrid.net`, and forward your support address to an address on that subdomain.
   2. In SendGrid's **Inbound Parse**, add that subdomain with the provider's **email-in address** from CeDesk, and tick **POST the raw, full MIME message**.
   3. Add a signing **security policy** to the parse setting, and paste its public key into CeDesk. CeDesk refuses any email that isn't signed with that key.
4. Optional, for delivery events (delivered, bounced, spam reports): in SendGrid's **Event Webhook**, use the provider's **events address** from CeDesk, turn on **Signed Event Webhook**, and paste its verification key into CeDesk.
5. Turn off click and open tracking in SendGrid: they rewrite the email.

## Add Mailgun

1. In Mailgun, add and verify your sending domain (its DNS records), and note its region (US or EU).
2. In CeDesk, add a provider of kind **Mailgun** with the domain, the region and an API key (a domain sending key is enough).
3. Enter the **HTTP webhook signing key** from Mailgun (**Settings > API Security**). CeDesk checks every email and event Mailgun posts against it.
4. Optional, to receive email through Mailgun: create a **Route** whose action forwards to the provider's **email-in address** from CeDesk. That address ends in `mime`, so Mailgun posts the whole email.
5. Optional, for delivery events: add the provider's **events address** as a webhook for delivered, failed (permanent and temporary) and complained.
6. Turn off click and open tracking in Mailgun: they rewrite the email.

> **Note:** A Mailgun **sandbox** domain only sends to recipients you authorised in Mailgun. Use your own domain to go live.

## Add Postmark

1. In Postmark, open your **server** and copy its **Server API token** (Servers > API Tokens; not the account token). Note the message stream for your replies (usually `outbound`).
2. In CeDesk, add a provider of kind **Postmark** with the token and the stream. CeDesk sends through Postmark's SMTP and keeps its own Message-ID, so customers' answers find their ticket.
3. Choose a **webhook password** of at least 16 random characters. Postmark doesn't sign what it posts, so CeDesk checks this password instead.
4. Optional, to receive email through Postmark (Pro or Platform plan): set the server's **inbound webhook** to the provider's **email-in address**, with the password added (`https://postmark:PASSWORD@...`), and turn on **Include raw email content**.
5. Optional, for delivery events: add a webhook with the provider's **events address** (with the password, as above) for Delivery, Bounce and Spam Complaint.

> **Note:** A new Postmark account sends only to addresses on its own domain until Postmark approves it. Each email is at most 10 MB, and some file types (such as `.exe`) are refused.

## When emails fail

- **Failed emails** shows each one with its provider and why it failed (for example, the provider rejected the sign-in, or your account is still in sandbox mode).
- After fixing the provider, use **Send all again** for that provider: its failed emails go back in the queue, 500 at a time. Each ticket gets a line saying who did it.
- If you moved the addresses to another provider, choose **through the address's provider now**. Each email then goes through the provider its address uses today.
- If a provider says it is getting too many emails, CeDesk waits as long as it asks (at most an hour) before trying that provider again. Nothing is lost.
- If a provider refuses one From address (an address that isn't a Zoho alias yet, or an SES domain not verified), only those emails fail. The provider's status stays as it was, and its **Test** lists the problem.

## Send a real test email

The connection test sends nothing. To check delivery, use **Send test email** on a support address that uses the provider.
