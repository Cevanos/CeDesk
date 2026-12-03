import type { CatalogEntry, ProviderOut } from "@/lib/api/email-provider-types";

/** The order the kinds are offered in. */
export const KIND_ORDER = ["ses", "zoho", "sendgrid", "mailgun", "postmark", "smtp"];

export const KIND_LABEL: Record<string, string> = {
  ses: "Amazon SES",
  zoho: "Zoho Mail",
  sendgrid: "SendGrid",
  mailgun: "Mailgun",
  postmark: "Postmark",
  smtp: "Other SMTP server",
};

export function sortCatalog(c: CatalogEntry[]): CatalogEntry[] {
  const rank = (k: string) => {
    const i = KIND_ORDER.indexOf(k);
    return i < 0 ? KIND_ORDER.length : i;
  };
  return [...c].sort((a, b) => rank(a.kind) - rank(b.kind));
}

export function kindLabel(kind: string, catalog?: CatalogEntry[]): string {
  return catalog?.find((c) => c.kind === kind)?.label ?? KIND_LABEL[kind] ?? kind;
}

/** Short labels for the API's error codes (tags and filters). The sentence itself comes from the API. */
export const ERROR_LABEL: Record<string, string> = {
  auth_failed: "Sign-in refused",
  sender_not_verified: "Sender not verified",
  recipient_rejected: "Recipient refused",
  suppressed: "Address suppressed",
  too_large: "Too large",
  attachment_blocked: "File type refused",
  rate_limited: "Slowed down (retrying)",
  quota_exceeded: "Quota used up (retrying)",
  account_paused: "Account paused",
  sandbox: "Sandbox account",
  provider_unavailable: "Provider unavailable (retrying)",
  timeout: "Timed out (retrying)",
  config_invalid: "Settings wrong",
  provider_disabled: "Provider turned off",
  providers_off: "Providers off on server",
  cannot_open_secret: "Re-enter password",
  imap_disabled: "IMAP off in mailbox",
  inbound_not_raw: "Email-in set up wrong",
};

export const errorLabel = (code?: string | null) =>
  code ? (ERROR_LABEL[code] ?? code.replace(/_/g, " ")) : "";

export const STATUS_PILL: Record<string, { tone: "success" | "neutral" | "danger"; text: string }> =
  {
    active: { tone: "success", text: "Connected" },
    unverified: { tone: "neutral", text: "Not tested" },
    error: { tone: "danger", text: "Needs attention" },
  };

/** `••••abcd` for a stored secret's last four characters. */
export const maskedHint = (hint?: string | null) => (hint ? `••••${hint.slice(-4)}` : "");

/** Providers whose last test or send needs the Admin. */
export const providersInError = (list: ProviderOut[] | undefined) =>
  (list ?? []).filter((p) => p.status === "error");

/**
 * Postmark only accepts the addresses with the Admin's password in them:
 * `https://postmark:PASSWORD@host/path`. Null when there is no address or no password yet.
 */
export function postmarkUrl(url: string | null | undefined, password: string): string | null {
  if (!url || !password) return null;
  try {
    const u = new URL(url);
    u.username = "postmark";
    u.password = password;
    return u.toString();
  } catch {
    return null;
  }
}

/** A random 24-character password with no colon, for Postmark's email-in. */
export function generatePassword(length = 24): string {
  const chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
  const bytes = new Uint32Array(length);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => chars[b % chars.length]).join("");
}
