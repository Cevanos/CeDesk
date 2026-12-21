/** Shapes for the AI features (see refDoc/CEDESK_AI_NATIVE_FRONTEND_GUIDE). Fields are tolerant: the API may add more. */

export type AiState =
  "ok" | "not_connected" | "key_unreadable" | "off" | "down" | "credits_exhausted" | "daily_cap";

export type AiFeatureKey =
  | "summary"
  | "improve"
  | "translate"
  | "draft"
  | "orders"
  | "contact"
  | "ai_report"
  | "drafts_ahead"
  | "autonomy"
  | "handover_insights"
  | "briefing"
  | "simulation"
  | "ask"
  | "import_mapping"
  | "nl_rules"
  | "learning"
  | "weekly_summary"
  | "help_gaps"
  | "cross_language"
  | "triage";

export type AiFeatureStatus = "available" | "locked" | "off" | "paused" | "no_access" | "not_built";

export interface AiFeatureState {
  state: AiFeatureStatus;
  reason?: string | null;
}

// ---------------------------------------------------------------- settings

export interface AiOff {
  off: boolean;
  reason?: string | null;
  changed_by?: string | null;
  changed_at?: string | null;
}

export interface AiUsageRow {
  day: string;
  feature: string;
  calls: number;
  failed: number;
  credits: number;
}

export interface AiUsage {
  from?: string;
  to?: string;
  rows: AiUsageRow[];
  today?: { calls: number } | number;
  daily_cap?: number | null;
  feature_caps?: Record<string, number>;
  credit_balance?: number | null;
  credits_checked_at?: string | null;
}

export interface AiSettings {
  daily_cap: number;
  feature_caps: Record<string, number>;
  learning_enabled: boolean;
}

export interface AiGuardrails {
  link_hosts: string[];
  block_words: string[];
  never_vip: boolean;
  never_negative: boolean;
  never_first_contact: boolean;
  /** Never send an automatic AI reply on an escalated ticket. */
  never_escalated?: boolean;
  max_reopens: number;
  max_amount: number | null;
  currency: string | null;
}

export interface AiHealth {
  state: AiState;
  health: "ok" | "down" | "credits_exhausted" | (string & {});
  since?: string | null;
  reason?: string | null;
  next_check_at?: string | null;
  credit_balance?: number | null;
  credits_checked_at?: string | null;
}

// ---------------------------------------------------------------- autonomy

export const AUTONOMY_KINDS = [
  "reply",
  "note",
  "tag",
  "priority",
  "type",
  "fields",
  "route",
  "assign",
  "pending",
  "close",
  "merge",
  "refund",
] as const;
export type AutonomyKind = (typeof AUTONOMY_KINDS)[number];

export type AutonomyLevel = "off" | "suggest" | "ask_first" | "automatic";
export const AUTONOMY_LEVELS: AutonomyLevel[] = ["off", "suggest", "ask_first", "automatic"];

export interface AutonomyLimits {
  min_confidence?: number;
  max_amount?: number | null;
  currency?: string | null;
  never_vip?: boolean;
  never_negative?: boolean;
  never_first_contact?: boolean;
  max_reopens?: number;
  teams?: string[];
  /** UTC hours the AI may act, e.g. { from: 8, to: 18 }. */
  hours?: { from?: number; to?: number } | null;
  /** Phase 3: only act on their own when AI Triage says the AI can resolve the ticket. */
  only_ai_resolvable?: boolean;
}

export interface TrackRecord {
  proposed?: number;
  unchanged?: number;
  edited?: number;
  rejected?: number;
  expired?: number;
  undone?: number;
  /** Percent values 0-100 when the API sends them ready-made. */
  unchanged_pct?: number;
  edited_pct?: number;
  rejected_pct?: number;
  expired_pct?: number;
  undone_pct?: number;
}

export interface AutonomyRow {
  kind: AutonomyKind;
  level: AutonomyLevel;
  effective_level: AutonomyLevel;
  max_level: AutonomyLevel;
  limits: AutonomyLimits;
  locked?: boolean;
  locked_reason?: string | null;
  etag: string;
  track_record?: TrackRecord;
}

export interface AiOutcomeRow {
  kind?: string;
  team_id?: string | null;
  team_name?: string | null;
  used: number;
  edited: number;
  rejected: number;
  expired: number;
  undone: number;
  open: number;
}

export type SimulationState =
  "queued" | "running" | "done" | "failed" | "cancelled" | (string & {});

export interface SimulationCounters {
  checked: number;
  would_execute: number;
  would_ask: number;
  would_suggest: number;
  blocked: number;
  later_edited: number;
  later_rejected: number;
  later_undone: number;
  by_kind?: Record<string, Partial<Record<string, number>>>;
}

export interface SimulationSample {
  ticket_id?: string;
  ticket_label?: string;
  kind?: string;
  outcome?: string;
  reason?: string | null;
  confidence?: number | null;
  later?: string | null;
}

export interface Simulation {
  id: string;
  state: SimulationState;
  days?: number;
  counters?: SimulationCounters;
  samples?: SimulationSample[];
  error?: string | null;
}

export interface LearningExample {
  id: string;
  draft: string;
  sent: string;
  ticket_id?: string | null;
  created_at?: string;
}

// ---------------------------------------------------------------- action log

export type AiActionState =
  | "suggested"
  | "awaiting_approval"
  | "executed"
  | "approved"
  | "rejected"
  | "expired"
  | "undone"
  | "failed"
  | "blocked"
  | (string & {});

export interface AiSource {
  title?: string;
  url?: string;
  article_id?: string;
}

export interface AiAction {
  id: string;
  ticket_id?: string | null;
  ticket_label?: string | null;
  feature?: string | null;
  kind: string;
  state: AiActionState;
  reason?: string | null;
  confidence?: number | null;
  sources?: AiSource[];
  before?: unknown;
  after?: unknown;
  /** What the AI proposes, e.g. `{ text }` for a suggested reply. */
  proposed?: { text?: string | null } | null;
  /** Why a failed action failed. */
  error?: string | null;
  reversible?: boolean;
  decided_by?: { id?: string; name?: string } | string | null;
  decided_at?: string | null;
  verified_at?: string | null;
  undone_by?: { id?: string; name?: string } | string | null;
  undone_at?: string | null;
  created_at: string;
}

export interface AiActionPage {
  items: AiAction[];
  next_cursor: string | null;
}

export interface AiActionFilters {
  ticket_id?: string;
  feature?: string;
  state?: string;
  from?: string;
  to?: string;
}

// ---------------------------------------------------------------- ticket page

export type ConfidenceBand = "high" | "medium" | "low" | (string & {});

export interface AiDraft {
  id: string;
  body: string;
  confidence?: number | null;
  confidence_band?: ConfidenceBand | null;
  sources?: AiSource[];
  state?: string;
  examples_used?: number | null;
  created_at?: string;
}

export interface AiDraftResponse {
  draft: AiDraft | null;
  state?: string;
}

export type DraftRejectReason = "wrong_facts" | "tone" | "not_needed" | "other";

// ---------------------------------------------------------------- briefing

export interface BriefingAction {
  label: string;
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  path: string;
}

export interface BriefingItem {
  kind: string;
  id: string;
  ticket_id?: string | null;
  title: string;
  why?: string | null;
  rank?: number;
  actions?: BriefingAction[];
}

export interface Briefing {
  state: string;
  built_at?: string | null;
  summary?: string | null;
  since?: {
    handled?: number;
    solved_alone?: number;
    handed_over?: number;
    drafts_ready?: number;
    auto_actions?: number;
    undone?: number;
  };
  needs_you: BriefingItem[];
  next_cursor: string | null;
}

// ---------------------------------------------------------------- ask

export type AskType = "search" | "question" | "change" | "unclear" | "refused" | (string & {});

export interface AskTicket {
  id: string;
  label?: string;
  subject?: string;
  status?: string;
  priority?: string;
  assignee_name?: string | null;
}

export interface AskResponse {
  id: string;
  type: AskType;
  message?: string | null;
  filter?: unknown;
  list_filter?: Record<string, string | number | boolean | string[] | null | undefined> | null;
  count?: number | null;
  tickets?: AskTicket[];
  report?: unknown;
  phrased_by_ai?: boolean;
  change?: unknown;
  proposal_id?: string | null;
  reversible?: boolean;
}

export interface AskConfirmResult {
  done: number;
  unchanged: number;
  failed: unknown[];
  action_ids: string[];
}

// ---------------------------------------------------------------- rules in words

export interface RuleFromText {
  rule?: Record<string, unknown> | null;
  explanation?: string | null;
  unsure?: string[];
  problems?: string[];
  replay_id?: string | null;
  replay_note?: string | null;
  confidence?: number | null;
}

// ---------------------------------------------------------------- weekly summary

export interface AiWeeklySummary {
  ai_state?: AiState;
  reason?: string | null;
  period?: { from: string; to: string };
  state: string;
  text?: string | null;
  suggestion?: string | null;
  /** Free-form JSON from the server: scalars, nested objects, arrays. Never render it directly. */
  numbers?: Record<string, AiJsonValue> | null;
  created_at?: string;
  updated_at?: string;
}

export type AiJsonValue =
  string | number | boolean | null | AiJsonValue[] | { [key: string]: AiJsonValue };

export interface AiSummarySettings {
  day: number;
  hour: number;
}

// ---------------------------------------------------------------- imports

export interface AiMappingItem {
  source: string;
  cedesk: string | null;
  confidence?: number;
  reason?: string | null;
  check?: boolean;
}

export interface AiGroupMapping {
  source_id: string;
  team_id: string | null;
  source?: string;
  confidence?: number;
  reason?: string | null;
  check?: boolean;
}

export interface AiMappingSuggestions {
  made_at?: string;
  groups: AiGroupMapping[];
  tags: AiMappingItem[];
  fields: AiMappingItem[];
}

// ---------------------------------------------------------------- help center

export interface SearchMiss {
  query: string;
  count: number;
  last_at?: string;
}

export interface VoteReason {
  id?: string;
  reason: string;
  created_at?: string;
}

export interface HelpGap {
  id: string;
  title?: string;
  topic?: string;
  state: string;
  count?: number;
  examples?: string[];
  article_id?: string | null;
}

export interface AiEditSuggestion {
  id?: string;
  text?: string;
  body?: string;
  reason?: string | null;
  created_at?: string;
}

// ---------------------------------------------------------------- handover insights

export interface HandoverInsight {
  id: string;
  reason?: string | null;
  topic?: string | null;
  count: number;
  state?: string;
  examples?: { ticket_id: string; label?: string; subject?: string }[];
  suggestion?: string | null;
  kind?: string | null;
  cevanos_suggestion_id?: string | null;
  sent_at?: string | null;
}

export interface HandoverInsights {
  week?: string;
  items: HandoverInsight[];
}
