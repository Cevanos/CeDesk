/** Email providers (Settings › Email › Providers). Shapes follow refDoc/EMAIL_PROVIDERS_UI.md. */

export type ProviderKind = "ses" | "zoho" | "sendgrid" | "mailgun" | "postmark" | "smtp";
export type InboundMode = "forward" | "imap" | "webhook" | "none";
export type ProviderStatus = "active" | "unverified" | "error";

export interface CatalogEntry {
  kind: ProviderKind | (string & {});
  label: string;
  inbound_modes?: InboundMode[];
  smtp_ports?: number[];
  regions?: string[];
  receiving_regions?: string[];
  data_centres?: string[];
  note?: string | null;
}

export interface SesIdentity {
  verified?: boolean;
  dkim?: string | boolean | null;
  mail_from?: string | boolean | null;
}

export interface ProviderCapabilities {
  // ses
  sandbox?: boolean;
  sending_enabled?: boolean;
  max_24_hour_send?: number;
  max_send_rate?: number;
  sent_last_24_hours?: number;
  identities?: Record<string, SesIdentity>;
  // zoho
  aliases_needed?: string[];
  // mailgun
  domain_checked?: boolean;
  domain_state?: string | null;
  // smtp, zoho with IMAP
  imap?: boolean;
}

export interface ProviderOut {
  id: string;
  kind: ProviderKind | (string & {});
  name: string;
  enabled: boolean;
  is_default: boolean;
  status: ProviderStatus | (string & {});
  status_code?: string | null;
  status_message?: string | null;
  config?: Record<string, unknown> | null;
  secret_hint?: string | null;
  inbound_mode?: InboundMode | (string & {}) | null;
  inbound_config?: Record<string, unknown> | null;
  inbound_secret_hint?: string | null;
  webhook_url?: string | null;
  events_url?: string | null;
  address_count?: number;
  last_sent_at?: string | null;
  last_received_at?: string | null;
  capabilities?: ProviderCapabilities | null;
}

export interface ProviderTestResult {
  ok: boolean;
  code?: string | null;
  message?: string | null;
  provider: ProviderOut;
}

export interface ProviderBody {
  kind?: string;
  name?: string;
  config?: Record<string, unknown>;
  secret?: string;
  inbound_mode?: string;
  inbound_config?: Record<string, unknown>;
  inbound_secret?: string;
  is_default?: boolean;
  enabled?: boolean;
  /** Sent after the Admin confirmed that addresses go back to the server's own sender. */
  move_to_server?: boolean;
}

export interface RetryAllResult {
  count: number;
  rerouted: number;
  more: boolean;
}
