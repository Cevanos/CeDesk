/** Sources that can be connected with the vendor's own sign-in page. */
export const OAUTH_SOURCES = ["helpscout", "hubspot", "zoho"] as const;

export type OAuthResult =
  | "connected"
  | "denied"
  | "expired"
  | "refused"
  | "try_again"
  | "wrong_account"
  | "account_taken"
  | "pick_org"
  | "unsupported_region"
  | "unavailable"
  | "wrong_member";

/** The message for `?import_oauth=<result>` on /settings/imports. */
export function oauthResultMessage(result: string, label: string): string {
  switch (result) {
    case "connected":
      return `${label} is connected.`;
    case "denied":
      return `${label} wasn't connected: access was not approved.`;
    case "expired":
      return "That sign-in link has expired. Please try again.";
    case "refused":
      return `${label} refused the connection. Please try again, or use API credentials.`;
    case "try_again":
      return `${label} didn't answer in time. Please try again in a minute.`;
    case "wrong_account":
      return `You signed in to a different ${label} account than this connection uses. Sign in to the original account.`;
    case "account_taken":
      return `This workspace already has data from another ${label} account. One account per workspace.`;
    case "pick_org":
      return "This Zoho account has several organisations. Enter the organisation id to import.";
    case "unsupported_region":
      return "Zoho Desk accounts in this region can't be imported yet (supported: US, EU, India, Australia, Japan).";
    case "wrong_member":
      return "This sign-in link was started by someone else. Start the connection again from your own account.";
    case "unavailable":
      return `Connecting with ${label} sign-in isn't available. Use API credentials.`;
    default:
      return `${label} wasn't connected. Please try again.`;
  }
}

/** A run or check failed because access ended and the Admin has to sign in again. */
export const needsReconnect = (message: string | null | undefined) =>
  !!message && message.includes("Connect again");

/** What the provider's redirect leaves in the URL when there is a code to finish. */
export type OAuthFinish = {
  source: string;
  connection: string | null;
  state: string;
  code: string;
  location?: string;
};

/**
 * Reads `?import_oauth=finish&source=…[&connection=…]#state=…&code=…[&location=…]`.
 * Returns null when this isn't a finish landing or the fragment lacks a state or code.
 */
export function parseOAuthFinish(search: string, hash: string): OAuthFinish | null {
  const q = new URLSearchParams(search);
  if (q.get("import_oauth") !== "finish") return null;
  const source = q.get("source");
  if (!source || !(OAUTH_SOURCES as readonly string[]).includes(source)) return null;
  const h = new URLSearchParams(hash.replace(/^#/, ""));
  const state = h.get("state");
  const code = h.get("code");
  if (!state || !code) return null;
  const location = h.get("location");
  return {
    source,
    connection: q.get("connection"),
    state,
    code,
    ...(location ? { location } : {}),
  };
}
