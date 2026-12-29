/** Domain types for the CeDesk API. Source: CEDESK_FRONTEND_GUIDE.md */

import type { AiFeatureKey, AiFeatureState, AiState } from "./ai-types";
import type { Resolution } from "./differentiator-types";
import type { FieldOutcome } from "./import-types";
export type Role = "light_agent" | "agent" | "supervisor" | "admin";
export type TicketStatus = "open" | "pending" | "resolved";
export type Priority = "urgent" | "high" | "medium" | "low";
export type AgentStatus = "available" | "on_break" | "transfers_only" | "offline";
export type ChannelGroup = "email" | "chat" | "messaging";
/** `reply` is what you send; a sent reply comes back as `agent`. `ai` is Cevanos's AI. */
export type MessageKind = "customer" | "agent" | "ai" | "note" | "system" | "reply";
/** `no_reply`: first-reply clock only; resolved in time without any agent reply (not "met"). */
export type SlaState = "on_track" | "close" | "breached" | "met" | "no_reply";
export type SlaKind = "first_reply" | "resolve";
export type Delivery = "pending" | "sent" | "failed" | "bounced";
export type ScanStatus =
  "not_scanned" | "clean" | "infected" | "scan_failed" | "erased" | (string & {});

/**
 * What the sign-in call answers. When `two_factor_required` is true there is no session yet:
 * ask for the code (POST auth/2fa). `password_expired` means only Change password works.
 */
export interface SignInResponse {
  member_id?: string;
  role?: Role;
  expires_at?: string;
  two_factor_required?: boolean;
  password_expired?: boolean;
}

/** What GET /me says this person may do (hide what `actions` does not list). */
export type AccessScope = "all" | "team_edit" | "team_only" | (string & {});
export interface Access {
  role?: Role;
  actions?: string[];
  scope?: AccessScope;
  /** Set for a role limited to one team (`scope: "team_only"`). */
  team_id?: string | null;
  team_name?: string | null;
  role_name?: string | null;
}

export interface Me {
  id: string;
  name: string;
  email: string;
  role: Role;
  workspace_name?: string;
  workspace?: string;
  workspace_id?: string;
  status?: AgentStatus | null;
  /** The workspace requires 2FA and this person has not set it up: send them to set it up. */
  two_factor_setup_required?: boolean;
  access?: Access;
  /** Cevanos is connected: show the AI buttons and cards only when this is true. */
  ai?: boolean;
  /** Overall AI state for the workspace (one banner when it is not `ok`). */
  ai_state?: AiState;
  /** Per-feature state: draw it available, disabled with a reason, hidden or not at all. */
  ai_features?: Partial<Record<AiFeatureKey, AiFeatureState>>;
}

export interface Contact {
  id?: string;
  name: string;
  email: string;
  vip?: boolean;
  customer_since?: string | null;
  other_tickets?: number;
  /** Phase 2 (CSAT): average rating 1-5 and how many ratings it is based on. */
  csat_average?: number | null;
  csat_count?: number;
  phone?: string | null;
}

/** A customer's satisfaction rating of a resolved ticket. */
export interface Csat {
  score: number;
  comment?: string | null;
  rated_at?: string | null;
}

export interface SlaClock {
  target_minutes: number;
  due_at: string;
  stopped_at: string | null;
  state: SlaState;
  /** Business minutes; negative once overdue. */
  minutes_left: number;
}

export interface TicketSla {
  policy: string | null;
  current: SlaKind;
  state: SlaState;
  paused: boolean;
  first_reply: SlaClock;
  resolve: SlaClock;
}

export interface Handover {
  summary?: string;
  reason?: string;
  channel_kind?: string;
  order_id?: string;
  verified?: string;
  [k: string]: unknown;
}

export interface TicketCompany {
  id: string;
  name: string;
  /** Detail only. The ticket counts are the ones the signed-in agent may see. */
  member_count?: number;
  open_tickets?: number;
  total_tickets?: number;
}

export interface TicketSummary {
  id: string;
  label: string;
  subject: string;
  status: TicketStatus;
  priority: Priority;
  channel: string | null;
  type_name: string | null;
  team_name: string | null;
  assignee_name: string | null;
  contact: Contact;
  company_id?: string | null;
  /** The customer's company. On the ticket detail it also carries the counts. */
  company?: TicketCompany | null;
  tags: string[];
  created_at: string;
  updated_at: string;
  topic?: string | null;
  sentiment?: string | null;
  language?: string | null;
  source?: string | null;
  sla?: TicketSla | null;
  /** False on a handover ticket until an agent clicks Accept. */
  accepted?: boolean;
  /** Phase 3 list chips: the ticket this one is a child of, how many children it has, where it was merged. */
  parent_id?: string | null;
  child_count?: number;
  merged_into_id?: string | null;
  /** Label (T-1042) of the ticket this one was merged into. */
  merged_into_label?: string | null;
  jira_keys?: string[];
  /** Agent inbox tools: when a snoozed ticket wakes up (ISO, with zone), null when not snoozed. */
  snoozed_until?: string | null;
  /**
   * Since when the customer waits for our answer (their first message after the last agent
   * or AI reply, ISO); null when the last word was ours.
   */
  waiting_since?: string | null;
  /** AI Triage (only filled when the workspace uses it). */
  triage_state?: "none" | "pending" | "done" | "failed" | "held";
  ai_intent?: string | null;
  ai_urgency?: "low" | "medium" | "high" | "urgent" | null;
  emotion?: string | null;
  emotion_intensity?: number | null;
  /** AI Triage Phase 2. */
  escalated_at?: string | null;
  escalation_reasons?: string[];
  spam_state?: "none" | "suspected" | "confirmed" | "cleared";
  spam_kind?: "marketing" | "phishing" | "abuse" | "irrelevant" | null;
  complexity?: "simple" | "standard" | "complex" | null;
  sla_risk?: "low" | "medium" | "high" | null;
  sla_risk_at?: string | null;
  sla_risk_factors?: {
    eta_minutes?: number;
    time_left_minutes?: number;
    factors?: string[];
  } | null;
  /** Who set which field: `{ priority: { src: "ai" | "person" | "rule" } }`. */
  set_by?: Record<string, { src: string; at?: string; by?: string | null }>;
}

export interface TicketList {
  items: TicketSummary[];
  next_cursor: string | null;
  counts: Partial<Record<TicketStatus | "snoozed" | "waiting", number>>;
}

export interface Message {
  id: string;
  kind: MessageKind;
  body: string;
  author_member_id: string | null;
  author_name?: string | null;
  mention_ids?: string[];
  attachments?: MessageFile[];
  /** Replies on email tickets only. */
  delivery?: Delivery | null;
  delivery_reason?: string | null;
  email?: { to: string[]; cc?: string[]; bcc?: string[] } | null;
  created_at: string;
  /** Imported messages only; information only, never used for replies. */
  recipients?: { to?: string[]; cc?: string[]; bcc?: string[] } | null;
  /** Sent by the AI by itself (or from an unchanged AI draft): show a "Sent by AI" badge. */
  sent_by_ai?: boolean;
  ai_action_id?: string | null;
  /** A stored translation of this message. */
  translation?: { language: string; text: string; from?: string | null } | null;
}

export interface MessageFile {
  id: string;
  name: string;
  size: number;
  mime: string;
  scan_status: ScanStatus;
}

export interface Ticket extends TicketSummary {
  description?: string | null;
  type_id?: string | null;
  team_id?: string | null;
  assignee_id?: string | null;
  fields?: Record<string, string | number | boolean | null | (string | number)[]>;
  reopen_count?: number;
  /** Phase 2: the customer's rating, or null when not rated. */
  csat?: Csat | null;
  messages: Message[];
  older_messages_cursor: string | null;
  handover: Handover | null;
  /** Who a reply will copy (read-only; the server decides it). */
  reply_cc?: string[];
  /** The resolution receipt, or null/missing when there is none (or the ticket was reopened). */
  resolution?: Resolution | null;
}

/** GET /tickets/{id}/messages: newest first. */
export interface MessagePage {
  messages: Message[];
  next_cursor: string | null;
}

export interface Attachment {
  id: string;
  name: string;
  size?: number;
  mime?: string;
  scan_status?: ScanStatus;
  message_id?: string | null;
  created_at?: string;
}

export interface NotificationItem {
  id: string;
  kind:
    | "assigned"
    | "mention"
    | "sla_breach"
    | "handover"
    | "side_reply"
    | "snooze_ended"
    | "following"
    | "incident"
    | "reply_bounced"
    | "scheduled_reply"
    | "escalation"
    | (string & {});
  text: string;
  ticket_id: string | null;
  read: boolean;
  created_at: string;
}
export interface NotificationList {
  items: NotificationItem[];
  unread: number;
}

export interface AgentRow {
  member_id: string;
  name: string;
  role: Role;
  /** `null` for a light agent: they have no availability to show. */
  status: AgentStatus | null;
  open_tickets: number;
  /** Open tickets per channel group (for example `{ email: 2, chat: 1 }`). */
  open_by_channel?: Partial<Record<ChannelGroup, number>>;
  channels: ChannelGroup[];
  capacity: Partial<Record<ChannelGroup, number>> | number | null;
  skills: string[];
  /** `false` for a deactivated member. `GET /agents` lists everyone on purpose. */
  is_active?: boolean;
  /** Active and the role replies to customers, so tickets can be assigned to them. */
  assignable?: boolean;
  /** The leave planned or going on, if any. */
  leave?: LeaveBadge | null;
}

export interface Member {
  id: string;
  name: string;
  email: string;
  role: Role;
  is_active: boolean;
  locked?: boolean;
}
export interface MemberList {
  items: Member[];
  next_after: string | null;
}

export interface Team {
  id: string;
  name: string;
  auto_assign: boolean;
  max_open_per_agent: number;
  member_ids: string[];
}

export interface TicketTypeField {
  key: string;
  label: string;
  kind: "text" | "number" | "select";
  options?: string[];
  required?: boolean;
  /** AI Triage may suggest a value for this field when it is empty. */
  ai_fill?: boolean;
}
export interface TicketType {
  id: string;
  name: string;
  fields: TicketTypeField[];
  required_skill?: string | null;
  /** Phase 2: customers can pick this type on the portal and web form. */
  for_customers?: boolean;
}

export interface ContactTickets {
  contact: Contact & { id: string };
  items: TicketSummary[];
  next_cursor?: string | null;
}

export interface SlaTarget {
  priority: Priority;
  first_reply_minutes: number;
  resolve_minutes: number;
  reads_as?: string;
  is_default?: boolean;
}
export interface SlaPolicy {
  id?: string;
  position: number;
  name: string;
  enabled: boolean;
  vip_only: boolean;
  channels: string[];
  priorities: string[];
  first_reply_minutes: number | null;
  resolve_minutes: number | null;
  /** An extra calendar's id; null = the Default calendar. */
  calendar_id?: string | null;
}
export interface Holiday {
  id?: string;
  /** YYYY-MM-DD */
  day: string;
  name: string;
}
/** An extra, named business-hours calendar (the Default one is `SlaSettings.calendar`). */
export interface SlaExtraCalendar {
  id: string;
  name: string;
  timezone: string;
  /** ISO weekdays: 1 = Monday ... 7 = Sunday */
  days: number[];
  opens: string;
  closes: string;
  always_open: boolean;
  holidays: Holiday[];
  /** Names of the policies that use this calendar. */
  used_by_policies: string[];
}
export interface SlaSettings {
  /** Set only on a `?preview=true` answer: how many open tickets' deadlines would move. */
  affected_open_tickets?: number | null;
  /** Extra calendars; empty when none were added. */
  calendars?: SlaExtraCalendar[];
  targets: SlaTarget[];
  policies: SlaPolicy[];
  policies_are_default: boolean;
  calendar: {
    timezone: string;
    days: number[];
    opens: string;
    closes: string;
    always_open: boolean;
    holidays: Holiday[];
    is_default: boolean;
  };
}

export interface SavedReply {
  id: string;
  shortcut: string;
  body: string;
  source?: string;
}

export type RuleEvent =
  "created" | "customer_replied" | "sla_breached" | "snooze_ended" | "time_passed" | "ai_triaged";

/** What a time-passed rule counts from. */
export type TimerSince = "our_reply" | "customer_message" | "created";
export type TimerUnit = "minutes" | "hours" | "days";
export interface RuleTimer {
  since: TimerSince;
  /** Always a whole number of `unit`. */
  minutes: number;
  unit: TimerUnit;
}
export interface Rule {
  id: string;
  name: string;
  enabled: boolean;
  position: number;
  event: RuleEvent;
  conditions: Record<string, unknown>[];
  actions: Record<string, unknown>[];
  problems: string[];
  /** Phase 5 safeguards. */
  max_runs_per_hour?: number;
  max_runs_per_day?: number;
  /** Only on time-passed rules. */
  timer?: RuleTimer | null;
  /** Read-only. The rule only counts moments from this time on. Null while off. */
  active_since?: string | null;
}
export interface Macro {
  id: string;
  name: string;
  position: number;
  steps: Record<string, unknown>[];
  problems: string[];
}

export interface EmailAddress {
  id: string;
  address: string;
  name: string;
  signature: string;
  is_default: boolean;
  /** Phase 2: forwarding and DNS checks. */
  forwarding?: ForwardingState | null;
  dns?: DnsState | null;
  dkim_selector?: string | null;
  /** The CeDesk inbox to forward this address to. */
  forward_to?: string | null;
  /** `true`: email to this address is not taken in yet. Missing on older servers. */
  needs_proof?: boolean;
  /** `true`: the forwarding check came back. Campaigns need this. */
  ownership_proved?: boolean;
  /** Email providers: the address's own choice (null = the workspace default). */
  provider_id?: string | null;
  sends_through?: "server" | "provider" | "microsoft" | (string & {});
  /** The provider it actually uses. */
  effective_provider_id?: string | null;
  /** Microsoft 365 connection: null for a normal address. */
  microsoft?: MicrosoftState | null;
}

/** An address connected to its Microsoft 365 mailbox. */
export interface MicrosoftState {
  status: "connected" | "needs_reconnect" | "error" | (string & {});
  /** One sentence on why it needs attention. No customer data. */
  status_detail?: string | null;
  /** Only mail that arrived after this is read. */
  connected_since?: string | null;
  last_polled_at?: string | null;
  last_received_at?: string | null;
}

/** `waiting` = a check mail was sent and has not come back yet. */
export interface ForwardingState {
  status: "verified" | "not_checked" | "waiting" | (string & {});
  /** The address customers write to (X in "Forward X to Y"). */
  forward_from?: string | null;
  /** The CeDesk inbox it must be forwarded to (Y). */
  forward_to?: string | null;
  checked_at?: string | null;
}
export interface DnsCheck {
  status: "pass" | "warn" | "fail" | "missing" | "not_checked" | (string & {});
  note?: string | null;
  /** The DNS record to publish, when one is needed. */
  record?: string | null;
}
export interface DnsState {
  spf?: DnsCheck | null;
  dkim?: DnsCheck | null;
  dmarc?: DnsCheck | null;
  checked_at?: string | null;
}

export interface FailedEmail {
  id: string;
  ticket_id: string | null;
  ticket_label: string | null;
  to: string[];
  subject: string;
  attempts: number;
  last_error: string | null;
  can_retry: boolean;
  created_at: string;
  via?: "smtp" | "microsoft" | "provider" | (string & {});
  provider_id?: string | null;
  error_code?: string | null;
}
export interface FailedEvent {
  id: string;
  event: string;
  ticket_id: string | null;
  occurred_at: string;
  failed_at: string;
  attempts: number;
  last_error: string | null;
}

export interface CevanosConnection {
  connected: boolean;
  readable: boolean;
  api_key_hint: string | null;
  close_on_resolve: boolean;
  team_id: string | null;
  team_name: string | null;
  updated_at: string | null;
  webhook_path: string;
  /** The events the Cevanos webhook must be subscribed to. Older servers do not send it. */
  webhook_events?: string[];
}

/* ------------------------------------------------------------------ *
 * Phase 2. Shapes are inferred from the backend's phase 2 notes
 * and read tolerantly; confirm field names against the API /docs page.
 * ------------------------------------------------------------------ */

export interface ReportSummary {
  created: number | null;
  resolved: number | null;
  open: number | null;
  first_reply_minutes: number | null;
  resolve_minutes: number | null;
  sla_met_pct: number | null;
  /** Resolved in time without any reply: left out of `sla_met_pct`. */
  sla_no_reply?: number | null;
  csat_average: number | null;
  csat_count: number | null;
  /** Open tickets already past an SLA target. */
  open_breaching: number | null;
  /** Share of ratings that were 4 or 5 stars, 0-100. */
  csat_happy_pct: number | null;
}
export interface ReportTeamRow {
  id: string | null;
  name: string;
  created: number | null;
  resolved: number | null;
  open: number | null;
  sla_met_pct: number | null;
  /** Share of the team's tickets answered within first-reply time; null if none measured. */
  first_reply_sla_met_percent?: number | null;
  /** How many tickets that percentage is out of. */
  first_reply_sla_measured?: number | null;
  csat_average: number | null;
}
export interface ReportAgentRow {
  id: string | null;
  name: string;
  team_name: string | null;
  role: string | null;
  status: string | null;
  resolved: number | null;
  open: number | null;
  first_reply_minutes: number | null;
  csat_average: number | null;
}
export interface TeamReport {
  from: string | null;
  to: string | null;
  summary: ReportSummary;
  /** Index 0 = 1 star ... index 4 = 5 stars. */
  csat: { score: number; count: number }[];
  teams: ReportTeamRow[];
  agents: ReportAgentRow[];
}

/** Topic name -> keywords. `redact_cards` masks card numbers in stored messages. */
export interface TriageSettings {
  topics: Record<string, string[]>;
  redact_cards: boolean;
  /** How many days back to look for possible duplicate tickets (1 to 30, default 7). */
  duplicate_window_days?: number;
  is_default?: boolean;
  /** How the API spells `topics`, so a save sends the same shape back. */
  shape?: "map" | "list";
}

export interface ReportArticleRow {
  id: string | null;
  title: string;
  helpful: number;
  not_helpful: number;
}

export interface PortalSettings {
  allowed_domains: string[];
  csat_survey: boolean;
  web_form: boolean;
  /** Show the agent's first name to customers (default on). */
  show_owner: boolean;
  /** Let customers attach files in the portal (default on). */
  customer_files: boolean;
  /** Let people attach files to the contact form (default off). */
  web_form_files: boolean;
}

/** What a customer may attach, from `GET portal/me` or `GET public/{ws}/form`. */
export interface PortalFileLimits {
  enabled: boolean;
  max_files: number;
  max_file_bytes: number;
  max_total_bytes: number;
  /** The portal lists what is refused. */
  blocked_extensions?: string[];
  /** The contact form lists the only types it takes. */
  allowed_extensions?: string[];
}

export type ArticleStatus = "draft" | "published";
export interface ArticleCategory {
  id: string;
  name: string;
  position?: number;
  /** Names in other languages, by language code: `{ hi: "भुगतान" }`. */
  name_translations?: Record<string, string>;
}
export interface Article {
  id: string;
  category_id: string | null;
  category_name?: string | null;
  title: string;
  body: string;
  status: ArticleStatus;
  helpful_count?: number;
  not_helpful_count?: number;
  updated_at?: string | null;
  /** SEO text, in the article's own (default) language. */
  slug?: string | null;
  suggested_slug?: string | null;
  meta_title?: string | null;
  meta_description?: string | null;
  canonical_url?: string | null;
  /** Languages that exist for this article (agent list rows). */
  locales?: string[];
  /** Public answers: the language served, and whether it is a fallback. */
  locale?: string;
  fallback?: boolean;
  available_locales?: string[];
  default_locale?: string;
  alternates?: ArticleAlternate[];
}

export interface ArticleAlternate {
  locale: string;
  slug?: string | null;
}

export interface ArticleTranslation {
  locale: string;
  title: string;
  body: string;
  status: ArticleStatus;
  slug?: string | null;
  suggested_slug?: string | null;
  meta_title?: string | null;
  meta_description?: string | null;
  canonical_url?: string | null;
  updated_at?: string | null;
  updated_by_name?: string | null;
}

export interface HelpCenterSettings {
  default_locale: string;
  seo_indexable: boolean;
}

export type DomainStatus = "pending" | "verified" | "failed" | string;
export interface HelpCenterDomain {
  domain: string;
  status: DomainStatus;
  dns?: { type?: string; name?: string; value?: string } | null;
  last_error?: string | null;
  failed_checks?: number;
}

/* Customer-facing (no agent login) */

export interface PublicCsat {
  workspace_name?: string | null;
  ticket_label?: string | null;
  subject?: string | null;
  /** Set when the ticket was already rated. */
  score?: number | null;
  comment?: string | null;
  already_rated?: boolean;
}

export interface PortalMessage {
  id: string;
  /** True for the signed-in customer's own messages. */
  from_customer: boolean;
  body: string;
  /** Ready to show: "You", "Acme assistant", "Neha · Acme Support". */
  author?: string | null;
  created_at: string;
  attachments?: PortalAttachment[];
}
export interface PortalAttachment {
  id: string;
  name: string;
  size?: number;
  mime?: string;
  scan_status?: ScanStatus;
}
export interface PortalTicketSummary {
  id: string;
  label: string;
  subject: string;
  status: TicketStatus;
  /** What to show the customer, e.g. "Waiting on you" for Pending. */
  status_label?: string | null;
  created_at: string;
  updated_at: string;
  /** Who handles it ("Priyanka", or the team's name), what it waits on, and the checked outcome. Any may be null. */
  owner_first_name?: string | null;
  pending_step?: string | null;
  outcome?: string | null;
  /** Someone else opened this ticket and shared it with the signed-in customer. */
  shared?: boolean;
  /** False = view only: hide the reply box. */
  can_reply?: boolean;
  /** First name of the person who opened a shared ticket. */
  shared_by?: string | null;
}
export type ShareRole = "view" | "reply";
/** One person a ticket is shared with (email only, never a name). */
export interface TicketShare {
  id: string;
  email: string;
  role: ShareRole;
  created_at: string;
}
export interface PortalTicket extends PortalTicketSummary {
  messages: PortalMessage[];
  /** The ticket type, e.g. "Shipping issue", and what the customer filled in (by field key). */
  type_id?: string | null;
  type_name?: string | null;
  fields?: Record<string, string | number | null> | null;
  csat?: Csat | null;
  /** The survey is on and the ticket is resolved. */
  workspace_name?: string | null;
}
export interface PortalSession {
  email?: string;
  name?: string | null;
  expires_at?: string;
  files?: PortalFileLimits;
}
/** One question a ticket type asks the customer (`FieldDefOut`). */
export interface TypeField {
  key: string;
  label: string;
  kind: "text" | "number" | "select";
  options: string[];
  required: boolean;
}
/** A ticket type the customer can pick, with the questions it asks. */
export interface PublicType {
  id: string;
  name: string;
  fields: TypeField[];
}
export interface PublicForm {
  workspace_name?: string | null;
  enabled?: boolean;
  types: PublicType[];
  /** Missing on an older server: no files. */
  files?: PortalFileLimits;
}
export interface PublicHelp {
  workspace_name?: string | null;
  categories: ArticleCategory[];
  articles: Article[];
  /** The language served and the workspace default. */
  locale?: string;
  default_locale?: string;
}

/* ---------- Imports from other help desks ---------- */

export type ImportKind = "contacts" | "tickets" | "articles" | "replies";

export interface ImportConnection {
  id: string;
  source: string;
  /** The account name at the source, e.g. "Acme Support". */
  label?: string | null;
  state?: string;
  /** Last 4 characters of the key. The key itself is never returned. */
  credentials_hint?: string | null;
  created_at?: string;
}

export interface ImportGroup {
  id: string;
  name: string;
  /** The team the API suggests for this group, matched by name. */
  suggested_team_id: string | null;
}
export interface ImportDiscovery {
  counts: Record<string, number>;
  groups: ImportGroup[];
  /** Source status -> our status, shown read-only. */
  status_map: { from: string; to: string }[];
  warnings: string[];
  /** AI mapping help: its state and any suggestions already made. */
  ai?: { state: string; reason?: string | null; suggestions?: unknown } | null;
  /** Source tags and fields seen, when the source tells us (for the manual mapping table). */
  source_tags?: string[];
  source_fields?: string[];
  /** Freshdesk custom statuses the Admin must map to open / pending / resolved. */
  statuses?: { code: string; label: string }[];
}
export interface ImportDryRun {
  will_create: Record<string, number>;
  already_imported: Record<string, number>;
  warnings: string[];
  /** The custom field plan: one row per field the source defines. */
  fields?: FieldOutcome[];
}

export type ImportRunState = "queued" | "running" | "done" | "failed" | (string & {});
export interface ImportRun {
  id: string;
  connection_id?: string | null;
  source: string;
  label?: string | null;
  state: ImportRunState;
  kinds: string[];
  /** Per kind: created / skipped, plus `files`, `sync` and the like. */
  counts: Record<string, Record<string, number> | number>;
  sync_on: boolean;
  last_sync_at: string | null;
  last_error: string | null;
  started_by?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  outcome?: ImportOutcome | null;
  retry_attempts?: number;
  report?: ImportReport | null;
  open_checks: number;
  signed_off_at: string | null;
  signed_off_by_id: string | null;
  signed_off_by: string | null;
  sign_off_note: string | null;
  accepted_exceptions: number | null;
}

export type ImportOutcome =
  "in_progress" | "complete" | "complete_with_exceptions" | "failed" | (string & {});

export interface ImportReport {
  open_failures: number;
  losses: { key: string; count: number; meaning: string }[];
  warnings: string[];
  /** Per kind. `in_source` and `difference` are null when the source can't count. */
  reconciliation: Record<
    string,
    { in_source: number | null; accounted_for: number; difference: number | null }
  >;
}

export interface ImportFailure {
  id: string;
  kind: string;
  external_id: string;
  category: "not_found" | "temporary" | "incomplete" | (string & {});
  last_error: string | null;
  attempts: number;
  last_failed_at: string | null;
  status: "open" | "resolved" | "dismissed" | (string & {});
}
export interface ImportFailurePage {
  failures: ImportFailure[];
  next_cursor: string | null;
}

export type ImportCheckState = "open" | "accepted";
export interface ImportCheckProblem {
  kind: "messages" | "attachments" | "tags" | "status" | "priority" | "fields" | "csat";
  expected: unknown;
  saved: unknown;
  changed_since_import: boolean;
  note: string | null;
}
export interface ImportCheck {
  id: string;
  ticket_id: string;
  ticket_number: number;
  ticket_subject: string;
  external_id: string;
  state: ImportCheckState;
  checked_at: string;
  problems: ImportCheckProblem[];
}
export interface ImportCheckPage {
  checks: ImportCheck[];
  next_cursor: string | null;
}
export interface ImportRecheckResult {
  run_id: string;
  checked: number;
  with_problems: number;
  open: number;
  changed_since_import: number;
}

/** A saved ticket-list view (GET /views). `filters` are GET /tickets query params. */
export interface SavedView {
  id: string;
  name: string;
  filters: Record<string, string>;
  shared: boolean;
  owner_id: string;
  owner_name?: string | null;
  can_edit: boolean;
  created_at: string;
  updated_at: string;
}

export interface Follower {
  member_id: string;
  name: string;
  email?: string | null;
  is_active?: boolean;
  added_by?: string | null;
  added_by_name?: string | null;
  created_at: string;
}

export interface FollowerList {
  followers: Follower[];
  /** Whether the signed-in user follows the ticket. */
  following: boolean;
}

export type BulkAction =
  | { action: "assign"; assignee_id: string | null }
  | { action: "set_team"; team_id: string | null }
  | { action: "set_status"; status: TicketStatus }
  | { action: "set_priority"; priority: Priority }
  | { action: "add_tags"; tags: string[] }
  | { action: "remove_tags"; tags: string[] }
  | { action: "snooze"; until: string }
  | { action: "unsnooze" };

export interface BulkResultItem {
  ticket_id: string;
  ok: boolean;
  error: { code: string; message: string } | null;
}
export interface BulkResult {
  results: BulkResultItem[];
  succeeded: number;
  failed: number;
  batch_id: string | null;
  undo_until: string | null;
}

export interface BulkUndoResultItem {
  ticket_id: string;
  ok: boolean;
  outcome: "restored" | "skipped" | "failed";
  reason: string | null;
}
export interface BulkUndoResult {
  results: BulkUndoResultItem[];
  restored: number;
  skipped: number;
  failed: number;
}

export interface SlaClockExplained {
  state: SlaState;
  source: "recorded" | "live";
  policy: string | null;
  target_minutes: number;
  started_at: string;
  due_at: string;
  stopped_at: string | null;
  used_minutes: number;
  paused_minutes: number;
  calendar: {
    /** The extra calendar's name; null for the Default calendar. */
    name?: string | null;
    timezone: string;
    days: number[];
    opens: string;
    closes: string;
    always_open: boolean;
    holidays: { day: string; name: string }[];
  };
  owner: {
    assignee_id: string | null;
    assignee_name: string | null;
    team_id: string | null;
    team_name: string | null;
  } | null;
  reply: { kind: string; author: string | null; at: string } | null;
  recorded_at: string | null;
  /** Set when the ticket was handed over for leave cover. */
  handover?: SlaHandover | null;
}
export interface SlaHandover {
  reason: "leave cover";
  from_name: string | null;
  /** `null`: left unassigned. */
  to_name: string | null;
  at: string;
  minutes_left: number;
  inherited_late: boolean;
}
export interface SlaExplanation {
  first_reply: SlaClockExplained;
  resolve: SlaClockExplained;
}

export interface AutoCloseSettings {
  enabled: boolean;
  after_days: number;
  notice: string | null;
  updated_at: string | null;
  updated_by_name: string | null;
}

export interface TranscriptResult {
  to: string;
  to_customer: boolean;
  messages: number;
}

/* ---------- Phase 6: email campaigns ---------- */

export type CampaignState =
  "draft" | "scheduled" | "sending" | "paused" | "sent" | "cancelled" | "failed";

export interface CampaignStats {
  recipients: number;
  queued: number;
  sending: number;
  sent: number;
  failed: number;
  bounced: number;
  skipped: number;
  cancelled: number;
  opened: number;
  opens: number;
  unsubscribed: number;
  complained: number;
}

export interface Campaign {
  id: string;
  name: string;
  state: CampaignState;
  segment_id: string | null;
  segment_name: string | null;
  subject: string;
  body: string;
  from_address_id: string | null;
  from_address: string | null;
  from_name: string | null;
  track_opens: boolean;
  scheduled_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  last_error: string | null;
  created_by: string | null;
  created_by_name: string | null;
  created_at: string;
  updated_at: string;
  stats: CampaignStats;
  problems: string[];
}

export interface CampaignSettings {
  postal_address: string | null;
  updated_at: string | null;
  max_recipients: number;
  daily_cap: number;
  per_minute: number;
}

export interface CampaignAudience {
  in_segment: number;
  not_mailable: number;
  suppressed: number;
  recipients: number;
  sent_last_24h: number;
  queued: number;
  daily_cap: number;
  max_recipients: number;
  problem: string | null;
}

export interface CampaignPreview {
  subject: string;
  text: string;
  html: string;
  contact_id: string | null;
  contact_name: string | null;
}

export type RecipientStatus =
  "queued" | "sending" | "sent" | "failed" | "bounced" | "skipped" | "cancelled";

export interface CampaignRecipient {
  id: string;
  contact_id: string | null;
  /** Null for an erased customer. */
  email: string | null;
  name: string | null;
  status: RecipientStatus | (string & {});
  attempts: number;
  error: string | null;
  queued_at: string | null;
  sent_at: string | null;
  failed_at: string | null;
  bounced_at: string | null;
  first_opened_at: string | null;
  open_count: number;
  unsubscribed_at: string | null;
  complained_at: string | null;
}

export type SuppressionReason = "unsubscribed" | "hard_bounce" | "complaint" | "manual" | "erased";

export interface SuppressionEntry {
  id: string;
  /** Null for an erased customer. */
  email: string | null;
  reason: SuppressionReason;
  source: "link" | "one_click" | "bounce" | "complaint" | "admin" | "erase" | (string & {});
  campaign_id: string | null;
  campaign_name: string | null;
  note: string | null;
  created_by: string | null;
  created_by_name: string | null;
  created_at: string;
}

export interface PublicUnsubscribe {
  workspace_name: string | null;
  unsubscribed: boolean;
}

/* ---------- scheduled replies ---------- */

export type ScheduledReplyStatus = "scheduled" | "returned" | "sent" | "cancelled" | "failed";
export interface ScheduledReply {
  id: string;
  ticket_id: string;
  author_id: string;
  author_name: string;
  body: string;
  attachment_ids: string[];
  send_at: string;
  hold_if_replied: boolean;
  status: ScheduledReplyStatus;
  reason: string | null;
}

/* ---------- leave cover ---------- */

export type LeaveScope = "due" | "all";
export type LeaveCoverMode = "agent" | "team" | "none";
export type LeaveStatus = "scheduled" | "activating" | "active" | "ended" | "cancelled";

export interface LeavePreview {
  member_id: string;
  member_name: string;
  starts_at: string;
  ends_at: string;
  days: number;
  scope: LeaveScope;
  open_count: number;
  pending_count: number;
  total: number;
  overdue: number;
  due_in_window: number;
  needs_attention: number;
  to_move: number;
  tickets: {
    id: string;
    label: string;
    subject: string;
    status: string;
    sla_due_at: string | null;
    snoozed_until: string | null;
  }[];
  candidates: {
    member_id: string;
    name: string;
    status: string;
    open: number;
    capacity: number;
    after: number;
  }[];
  free_slots: number;
}
export interface Leave {
  id: string;
  member_id: string;
  member_name: string;
  starts_at: string;
  ends_at: string;
  scope: LeaveScope;
  cover_mode: LeaveCoverMode;
  cover_member_id: string | null;
  cover_name: string | null;
  status: LeaveStatus;
  moved_count: number;
  unassigned_count: number;
  failed_count: number;
  created_by_name: string | null;
}
export interface LeaveBadge {
  id: string;
  starts_at: string;
  ends_at: string;
  status: "scheduled" | "activating" | "active";
  cover_mode: string;
  cover_name: string | null;
}
export interface LeaveInput {
  from_date: string;
  to_date: string;
  cover_mode: LeaveCoverMode;
  cover_member_id?: string;
  scope?: LeaveScope;
}
