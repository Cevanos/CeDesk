import type { Priority, TicketStatus } from "@/lib/api/types";

export interface TicketFilters {
  status: TicketStatus;
  scope?: "mine" | "unassigned" | "everyone";
  priority?: Priority | "";
  team?: string;
  /** Only tickets of this company's customers. */
  company_id?: string;
  q?: string;
  /** "" = all tickets, "any" = imported from anywhere, or one import source. */
  imported?: string;
  sort?: "priority" | "newest" | "oldest" | "updated" | "sla" | "waiting";
  /** "true" = only snoozed tickets, "false" = hide them, "" = all. */
  snoozed?: "true" | "false" | "";
  /**
   * "true" = only unresolved tickets whose customer wrote last (the Awaiting-reply tab, any
   * status: `status` is not sent), "false" = leave them out, "" = all.
   */
  waiting?: "true" | "false" | "";
  /** AI Triage filters: one value each. Left out of the object when not set. */
  ai_intent?: string;
  topic?: string;
  ai_urgency?: string;
  sentiment?: string;
  emotion?: string;
  language?: string;
  triage_state?: string;
  type_id?: string;
  /** Phase 2: one value each. `spam_state` not sent = everything except confirmed spam. */
  escalated?: string;
  spam_state?: string;
  sla_risk?: string;
  complexity?: string;
}

/** The AI Triage list filters (query params), each holding one value. */
export const TRIAGE_FILTER_KEYS = [
  "ai_intent",
  "topic",
  "ai_urgency",
  "sentiment",
  "emotion",
  "language",
  "triage_state",
  "type_id",
  "complexity",
] as const;
export type TriageFilterKey = (typeof TRIAGE_FILTER_KEYS)[number];

/** Allowed values for the filters that have a fixed list; the rest take any text. */
const TRIAGE_FILTER_VALUES: Partial<Record<TriageFilterKey, readonly string[]>> = {
  ai_urgency: ["low", "medium", "high", "urgent"],
  sentiment: ["negative", "neutral", "positive"],
  emotion: [
    "frustrated",
    "angry",
    "anxious",
    "confused",
    "disappointed",
    "sad",
    "happy",
    "grateful",
    "calm",
  ],
  triage_state: ["none", "pending", "done", "failed", "held"],
  complexity: ["simple", "standard", "complex"],
};

/**
 * Attention filters work without Cevanos (CeDesk escalates and scores SLA risk itself, and people
 * mark spam), so they are shown even when AI is locked. One value each.
 */
export const ATTENTION_FILTER_KEYS = ["escalated", "spam_state", "sla_risk"] as const;
export type AttentionFilterKey = (typeof ATTENTION_FILTER_KEYS)[number];
const ATTENTION_FILTER_VALUES: Record<AttentionFilterKey, readonly string[]> = {
  escalated: ["true"],
  spam_state: ["none", "suspected", "confirmed", "cleared"],
  sla_risk: ["low", "medium", "high"],
};

function attentionFromParams(sp: Pick<URLSearchParams, "get">): Partial<TicketFilters> {
  const out: Record<string, string> = {};
  for (const k of ATTENTION_FILTER_KEYS) {
    const v = sp.get(k);
    if (v && ATTENTION_FILTER_VALUES[k].includes(v)) out[k] = v;
  }
  return out;
}

/** Only the triage filters that are set to something the API accepts. */
function triageFromParams(sp: Pick<URLSearchParams, "get">): Partial<TicketFilters> {
  const out: Record<string, string> = {};
  for (const k of TRIAGE_FILTER_KEYS) {
    const v = sp.get(k);
    if (!v || v.length > 100) continue;
    const allowed = TRIAGE_FILTER_VALUES[k];
    if (!allowed || allowed.includes(v)) out[k] = v;
  }
  return out;
}

const STATUS_VALUES: readonly TicketStatus[] = ["open", "pending", "resolved"];
const SCOPE_VALUES = ["mine", "unassigned", "everyone"] as const;
const PRIORITY_VALUES: readonly Priority[] = ["urgent", "high", "medium", "low"];
export const IMPORT_SOURCES = [
  ["intercom", "Intercom"],
  ["zendesk", "Zendesk"],
  ["freshdesk", "Freshdesk"],
  ["gorgias", "Gorgias"],
  ["helpscout", "Help Scout"],
  ["hubspot", "HubSpot"],
  ["zoho", "Zoho Desk"],
  ["csv", "CSV file"],
] as const;
const IMPORTED_VALUES = ["", "any", ...IMPORT_SOURCES.map(([v]) => v)] as const;
const SORT_VALUES = ["priority", "newest", "oldest", "updated", "sla", "waiting"] as const;

function oneOf<T extends string>(allowed: readonly T[], value: string | null, fallback: T): T {
  return allowed.includes(value as T) ? (value as T) : fallback;
}

/**
 * Reads filters from URL params, ignoring anything that is not a known value
 * so a hand-edited or stale link can never send junk to the API.
 */
export function filtersFromParams(sp: Pick<URLSearchParams, "get">): TicketFilters {
  return {
    status: oneOf(STATUS_VALUES, sp.get("status"), "open"),
    scope: oneOf(SCOPE_VALUES, sp.get("scope"), "everyone"),
    priority: oneOf<Priority | "">([...PRIORITY_VALUES, ""], sp.get("priority"), ""),
    team: sp.get("team") ?? "",
    company_id: sp.get("company_id") ?? "",
    q: sp.get("q") ?? "",
    imported: oneOf<string>(IMPORTED_VALUES, sp.get("imported"), ""),
    sort: oneOf(SORT_VALUES, sp.get("sort"), "priority"),
    snoozed: oneOf<"true" | "false" | "">(["true", "false", ""], sp.get("snoozed"), ""),
    waiting: oneOf<"true" | "false" | "">(["true", "false", ""], sp.get("waiting"), ""),
    ...triageFromParams(sp),
    ...attentionFromParams(sp),
  };
}

/** The `GET /tickets` query for these filters: in the Waiting tab, every status. */
export function listQuery(f: TicketFilters): Partial<TicketFilters> {
  if (f.waiting !== "true") return f;
  const rest: Partial<TicketFilters> = { ...f };
  delete rest.status;
  return rest;
}

/** The `GET /tickets` params a saved view may hold. */
export const VIEW_FILTER_KEYS = [
  "status",
  "scope",
  "priority",
  "team",
  "q",
  "sort",
  "imported",
  "snoozed",
  "waiting",
] as const;

/** Saved-view keys the API takes as true/false, not text. */
const BOOLEAN_VIEW_KEYS: readonly string[] = ["snoozed", "waiting"];

/** Saved-view `filters` as the API wants them: "true"/"false" sent as booleans. */
export function viewFiltersToApi(
  filters: Record<string, string>,
): Record<string, string | boolean> {
  return Object.fromEntries(
    Object.entries(filters).map(([k, v]) =>
      BOOLEAN_VIEW_KEYS.includes(k) && (v === "true" || v === "false") ? [k, v === "true"] : [k, v],
    ),
  );
}

/** Saved-view `filters` from the API as text, the way the list's URL holds them. */
export function viewFiltersFromApi(filters: Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(filters ?? {})) {
    if (v !== null && v !== undefined) out[k] = String(v);
  }
  return out;
}

/** Current filters as saved-view `filters`: only set values, without the defaults the server drops. */
export function filtersToView(f: TicketFilters): Record<string, string> {
  // The Waiting tab spans every status, so its view has none.
  const out: Record<string, string> = f.waiting === "true" ? {} : { status: f.status };
  if (f.scope && f.scope !== "everyone") out.scope = f.scope;
  if (f.priority) out.priority = f.priority;
  if (f.team) out.team = f.team;
  if (f.q) out.q = f.q;
  if (f.imported) out.imported = f.imported;
  if (f.sort && f.sort !== "priority") out.sort = f.sort;
  if (f.snoozed) out.snoozed = f.snoozed;
  if (f.waiting) out.waiting = f.waiting;
  return out;
}

/** A saved view as a URL patch for the ticket list: every known key set or cleared. */
export function viewToPatch(filters: Record<string, string>): Record<string, string | null> {
  const patch: Record<string, string | null> = {};
  for (const k of VIEW_FILTER_KEYS) {
    const v = filters[k];
    patch[k] = v === undefined || v === "" || (k === "status" && v === "open") ? null : String(v);
  }
  return patch;
}
