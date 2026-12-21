/** "Bring rules over" from a Zendesk connection: the report the server answers with. */

export type RuleOutcome =
  | "would_create"
  | "draft_created"
  | "already_exists"
  | "cannot_convert"
  | "no_room"
  | "report_only";

export type RuleKind =
  | "trigger"
  | "automation"
  | "sla_policy"
  | "ticket_creation"
  | "hourly"
  | "ticket_update"
  | "workflow";

export type RuleCompatibility = "full" | "review" | "unsupported";

export interface RuleImportItem {
  kind: RuleKind;
  /** The Zendesk id. */
  source_id: string;
  title: string;
  outcome: RuleOutcome;
  /** The draft's CeDesk name (may end in " (2)"), else null. */
  name: string | null;
  /** The Zendesk rule's own flag. */
  active: boolean;
  /** Why it was refused or not placed. */
  reasons: string[];
  /** Converted, with a caveat. */
  notes: string[];
  /** Automations and SLA policies: what it does. */
  lines: string[];
  hint: string | null;
  /** A created draft that Replay can test. */
  can_replay: boolean;
  compatibility: RuleCompatibility | null;
  /** The source rule's own conditions and actions (credentials already removed). */
  original: unknown;
}

export interface RuleImportReport {
  preview: boolean;
  totals: Record<RuleOutcome, number>;
  sla_note: string | null;
  /** Every rule read from the source. */
  source_total: number | null;
  items: RuleImportItem[];
}
