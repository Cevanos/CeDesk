import { aiError } from "@/lib/ai";
import { ApiError } from "@/lib/api/client";

/** True for values with nothing to show: null, undefined, "", or an empty object/array. */
export function isBlank(v: unknown): boolean {
  if (v === null || v === undefined || v === "") return true;
  if (Array.isArray(v)) return v.length === 0;
  if (typeof v === "object") return Object.keys(v as object).length === 0;
  return false;
}

/** A before/after value as readable text: strings as they are, objects as `key: value` lines. */
export function readable(v: unknown): string {
  if (v === null || v === undefined || v === "") return "(empty)";
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  if (Array.isArray(v)) return v.map(readable).join(", ");
  if (typeof v === "object") {
    const o = v as Record<string, unknown>;
    return Object.entries(o)
      .map(([k, val]) => `${k.replace(/_/g, " ")}: ${readable(val)}`)
      .join("\n");
  }
  return String(v);
}

/** The text of a reply/note action, for editing before approval. */
export function actionText(after: unknown): string {
  if (typeof after === "string") return after;
  if (after && typeof after === "object") {
    const o = after as Record<string, unknown>;
    for (const k of ["text", "body", "content"])
      if (typeof o[k] === "string") return o[k] as string;
  }
  return "";
}

export const isTextKind = (kind: string) => kind === "reply" || kind === "note";

/** The sentence to show when Undo fails (409 changed_since shows the current value). */
export function undoError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "changed_since") {
      const cur =
        e.details.find((d) => /current|value/i.test(d.field))?.message ?? e.details[0]?.message;
      return cur
        ? `Someone changed it since. Current value: ${cur}`
        : `Someone changed it since.${e.message ? ` ${e.message}` : ""}`;
    }
    if (e.code === "not_reversible") return "Can't undo";
    if (e.code === "window_passed") return "Over 7 days";
  }
  return aiError(e);
}

export const who = (p: unknown): string | null =>
  !p ? null : typeof p === "string" ? p : ((p as { name?: string; id?: string }).name ?? null);
