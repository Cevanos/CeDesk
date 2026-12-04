/** Types for the differentiator features: migration readiness, replays and resolution receipts. */

/* ---------- #4 Migration readiness ---------- */

export type ReadinessStatus = "imports" | "needs_setup" | "cannot_move";

export interface PreMigrationItem {
  key: string;
  name: string;
  status: ReadinessStatus;
  count?: number | null;
  note?: string | null;
}
export interface PreMigration {
  source: string;
  items: PreMigrationItem[];
  totals: Partial<Record<ReadinessStatus, number>>;
  warnings: string[];
}

/** Only `problem` blocks go-live; `warning` is shown but doesn't. */
export type CheckStatus = "ok" | "warning" | "problem" | "skipped";
export interface CutoverCheck {
  key: string;
  status: CheckStatus;
  detail?: string | null;
}
export interface Cutover {
  run_id: string;
  source: string;
  ready: boolean;
  checks: CutoverCheck[];
}

/* ---------- #3 Workflow debugger ---------- */

export type ReplayState = "queued" | "running" | "done" | "failed" | "cancelled";
export interface ReplayChange {
  field: string;
  before?: string | null;
  after?: string | null;
}
export interface ReplaySample {
  ticket_id?: string | null;
  number?: number | string | null;
  subject?: string | null;
  changes?: ReplayChange[] | null;
  said?: string[] | null;
}
export interface ReplayConflict {
  ticket_id?: string | null;
  number?: number | string | null;
  subject?: string | null;
  field: string;
  tested_value?: unknown;
  other_rule?: string | null;
  other_value?: unknown;
  winner?: string | null;
}
export interface Replay {
  id: string;
  name?: string | null;
  kind: "rule" | "flow" | "workflow" | "sandbox";
  /** Sandbox replays: the event both rule sets ran for. */
  event?: string | null;
  /** Sandbox replays: where tickets end up, per side; empty or missing for other kinds. */
  team_counts?: {
    live?: Record<string, number>;
    draft?: Record<string, number>;
  };
  target_version?: number | null;
  state: ReplayState;
  /** Rule and sandbox replays: whether Resolved tickets were in scope. Workflow replays omit it. */
  include_resolved?: boolean;
  summary?: string | null;
  checked: number;
  matched: number;
  would_change: number;
  would_wait?: number | null;
  conflicts: number;
  samples?: ReplaySample[] | null;
  conflict_samples?: ReplayConflict[] | null;
  error?: string | null;
  requested_by_name?: string | null;
  created_at?: string | null;
  finished_at?: string | null;
}

/* ---------- #5 Resolution receipts ---------- */

export type ReceiptMode = "off" | "optional" | "required";
export interface ReceiptSettings {
  mode: ReceiptMode;
  required_teams: string[];
  updated_by_name?: string | null;
  updated_at?: string | null;
}

export type Verified = "unverified" | "agent" | "shopify" | "stripe";
export interface Resolution {
  action_taken: string;
  request?: string | null;
  result?: string | null;
  pending_item?: string | null;
  verified: Verified;
  customer_notified?: boolean | null;
  verified_at?: string | null;
  resolved_by_name?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}
/** What the resolve form sends. */
export interface ResolutionInput {
  action_taken: string;
  request?: string;
  result?: string;
  pending_item?: string;
  verified?: "agent" | "unverified";
  customer_notified?: boolean;
}

export interface ResolutionCounts {
  resolved: number;
  with_receipt: number;
  verified: number;
  verified_agent: number;
  verified_shopify: number;
  verified_stripe: number;
  pending: number;
  notified: number;
}
export interface ResolutionRow extends ResolutionCounts {
  id: string;
  name: string;
}
export interface ResolutionsReport {
  total: ResolutionCounts;
  teams: ResolutionRow[];
  agents: ResolutionRow[];
}

/* ---------- #2 Agent workspace: GET /tickets/{id}/context ---------- */

/** One line of "Still needed". The API words it; we only read what we need to link it. */
export interface ContextNeed {
  kind?: string | null;
  key?: string | null;
  label?: string | null;
  text?: string | null;
  detail?: string | null;
  count?: number | null;
}
export interface ContextCustomer {
  name?: string | null;
  email?: string | null;
  vip?: boolean | null;
  organization?: string | null;
  customer_since?: string | null;
  tickets?: number | null;
  csat_average?: number | null;
}
export interface ContextOtherTicket {
  id: string;
  label?: string | null;
  subject?: string | null;
  status?: string | null;
  channel?: string | null;
  waiting_since?: string | null;
}
export interface TicketContext {
  needs: ContextNeed[];
  customer: ContextCustomer | null;
  other_open_tickets: ContextOtherTicket[];
  waiting_since?: string | null;
  open_tasks: number;
  overdue_tasks: number;
  waiting_approvals: number;
  ai_proposals: number;
  open_children: number;
  incident: { id: string; label?: string | null; name?: string | null } | null;
  possible_duplicates: number;
}

/* ---------- #1 One customer, one issue ---------- */

export interface DuplicateSuggestion {
  id: string;
  label?: string | null;
  subject?: string | null;
  status?: string | null;
  channel?: string | null;
  created_at?: string | null;
  assignee_name?: string | null;
  team_name?: string | null;
  score?: number | null;
  reasons: string[];
  /** Found by the AI across languages (cross_language). */
  by_ai?: boolean;
  /** AI confidence, 0 to 1 (or 0 to 100). */
  confidence?: number | null;
  /** The two languages, e.g. ["hi", "en"] (this ticket's, then the other's). */
  languages?: string[] | null;
}
export interface PossibleDuplicates {
  window_days: number;
  suggestions: DuplicateSuggestion[];
  ai_state?: string | null;
  ai_reason?: string | null;
  /** The AI check is still running: show a spinner and look again soon. */
  ai_pending?: boolean;
}

export interface IssueTicket {
  id: string;
  label?: string | null;
  subject?: string | null;
  status?: string | null;
  channel?: string | null;
  assignee_name?: string | null;
  relation?: "this" | "linked" | "child" | "merged" | (string & {}) | null;
}
export interface IssueMessage {
  id?: string | null;
  ticket_id?: string | null;
  ticket_label?: string | null;
  channel?: string | null;
  author_name?: string | null;
  kind?: string | null;
  body?: string | null;
  created_at?: string | null;
}
export interface Issue {
  status: "open" | "pending" | "resolved" | (string & {});
  owner: { id: string; name: string } | null;
  tickets: IssueTicket[];
  messages: IssueMessage[];
  next_cursor: string | null;
}

/* ---------- #8 AI proposals ---------- */

export type ProposalKind = "reply" | "note" | "field_change";
export type ProposalState = "proposed" | "approved" | "edited_and_sent" | "rejected" | "expired";
export interface Proposal {
  id: string;
  key_name?: string | null;
  kind: ProposalKind;
  body: {
    text?: string;
    priority?: string;
    tags?: string[];
    fields?: Record<string, unknown>;
    type_id?: string | null;
    [k: string]: unknown;
  };
  state: ProposalState;
  reason?: string | null;
  decided_by_name?: string | null;
  decided_at?: string | null;
  created_at?: string | null;
}

/* ---------- #6 Incidents ---------- */

export type IncidentState = "suggested" | "open" | "resolved" | "dismissed";
export interface Incident {
  id: string;
  label: string;
  title: string;
  state: IncidentState;
  ticket_count: number;
  open_ticket_count?: number | null;
  owner?: { id: string; name: string } | null;
  team?: { id: string; name: string } | null;
  created_by_name?: string | null;
  created_at?: string | null;
  customer_update?: string | null;
  updates_sent?: number | null;
  kind?: "topic" | "tag" | null;
  value?: string | null;
}
export interface IncidentTicket {
  id: string;
  label?: string | null;
  subject?: string | null;
  status?: string | null;
  channel?: string | null;
  assignee_name?: string | null;
  customer_erased?: boolean | null;
  added_at?: string | null;
}
export interface IncidentDetail extends Incident {
  tickets: IncidentTicket[];
}
export interface IncidentList {
  incidents: Incident[];
  next_cursor: string | null;
}
export interface IncidentSettings {
  threshold: number;
  window_minutes: number;
}
export interface IncidentUpdatePreview {
  customers: number;
}
export interface IncidentUpdateResult {
  customers: number;
  sent: number;
  skipped: number;
  failed: { ticket_id?: string | null; ticket_label?: string | null; message: string }[];
}
export interface IncidentResolveResult {
  incident: Incident;
  update?: IncidentUpdateResult | null;
  tickets_resolved: number;
  failed: { ticket_id?: string | null; ticket_label?: string | null; message: string }[];
}

/* ---------- #10 Server control center ---------- */

export interface OpsCheck {
  name: string;
  result: "ok" | "problem" | "skipped";
  detail?: string | null;
  data?: Record<string, unknown> | null;
}
export interface OpsStatus {
  overall: string;
  checked_at?: string | null;
  checks: OpsCheck[];
}
