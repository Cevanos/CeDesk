import type { AiFeatureKey, AiFeatureState, AiState } from "@/lib/api/ai-types";
import { ApiError } from "@/lib/api/client";
import type { Me } from "@/lib/api/types";
import { hasAction } from "@/lib/permissions";

/** One feature's state from GET /me. Older answers without `ai_features` fall back to `ai`. */
export function featureState(me: Me | undefined, key: AiFeatureKey): AiFeatureState {
  const f = me?.ai_features?.[key];
  if (f) return f;
  if (me?.ai_features) return { state: "not_built" };
  return me?.ai === true
    ? { state: "available" }
    : { state: "locked", reason: "Available with Cevanos. Connect it in Settings." };
}

/** Draw the feature at all? (`no_access` and `not_built` are hidden.) */
export const featureVisible = (s: AiFeatureState) =>
  s.state === "available" || s.state === "locked" || s.state === "off" || s.state === "paused";

export const featureUsable = (s: AiFeatureState) => s.state === "available";

/** The `manage_ai` permission: Admins, and custom roles with the `ai` right. */
export function canManageAi(me: Me | undefined): boolean {
  return hasAction(me, "manage_ai", me?.role === "admin");
}

/** The one-line banner for a workspace-level state that is not `ok`; null when nothing to say. */
export function aiBanner(
  state: AiState | undefined,
): { tone: "warning" | "danger" | "info"; text: string } | null {
  switch (state) {
    case undefined:
    case "ok":
      return null;
    case "not_connected":
      return null; // Features show their own "locked" note; no banner nagging everyone.
    case "key_unreadable":
      return { tone: "danger", text: "The Cevanos connection needs to be set up again." };
    case "off":
      return { tone: "info", text: "AI is switched off for this workspace." };
    case "down":
      return {
        tone: "warning",
        text: "AI is paused: Cevanos is not answering. It resumes by itself.",
      };
    case "credits_exhausted":
      return { tone: "danger", text: "AI is paused: no AI credits left." };
    case "daily_cap":
      return { tone: "warning", text: "Today's AI limit is reached. It resets at midnight UTC." };
    default:
      return null;
  }
}

function waitText(seconds: number | null): string {
  if (!seconds) return "";
  if (seconds >= 3600) return ` Try again in about ${Math.round(seconds / 3600)} h.`;
  if (seconds >= 90) return ` Try again in about ${Math.round(seconds / 60)} min.`;
  return ` Try again in ${seconds} s.`;
}

/** The sentence to show when an AI call fails (section 0.2 of the guide, plus Undo's codes). */
export function aiError(e: unknown): string {
  if (!(e instanceof ApiError)) return "The AI request failed. Try again.";
  switch (e.code) {
    case "cevanos_not_connected":
      return "Connect Cevanos to use AI.";
    case "cevanos_refused":
      return "The Cevanos connection needs to be set up again.";
    case "ai_off":
      return "AI is switched off for this workspace.";
    case "ai_unavailable":
      return `AI is paused, Cevanos is not answering.${waitText(e.retryAfter)}`;
    case "ai_credits_exhausted":
      return "No AI credits left.";
    case "ai_daily_cap":
      return `Today's AI limit is reached.${waitText(e.retryAfter)}`;
    case "changed_since":
      return "Someone changed this since. Check the current value first.";
    case "not_reversible":
      return "Can't undo.";
    case "window_passed":
      return "Over 7 days, so it can't be undone any more.";
  }
  if (e.status === 410) return e.message || "This has expired.";
  return e.message && e.status !== 500 && e.status !== 429 ? e.message : e.userMessage;
}

/** True when the failure is one of the workspace-level AI conditions (not a one-off error). */
export function isAiBlocked(e: unknown): boolean {
  return (
    e instanceof ApiError &&
    [
      "cevanos_not_connected",
      "cevanos_refused",
      "ai_off",
      "ai_unavailable",
      "ai_credits_exhausted",
      "ai_daily_cap",
    ].includes(e.code)
  );
}

/**
 * "Run triage again" / backfill failures. On an own AI key a 429 means the key's daily limit;
 * the server says so in its message ("...daily limit for your AI key...").
 */
export function triageRunError(e: unknown): string {
  if (
    e instanceof ApiError &&
    e.status === 429 &&
    (e.code.includes("own_key") || /AI key/i.test(e.message))
  ) {
    return "Daily limit reached for your AI key; it resets at midnight UTC.";
  }
  return aiError(e);
}
