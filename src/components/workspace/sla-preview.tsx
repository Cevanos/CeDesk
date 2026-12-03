"use client";

import { useConfirm } from "@/components/ui/confirm";
import type { SlaSettings } from "@/lib/api/types";

/** Wording for the "this moves deadlines" box. */
export function affectedMessage(n: number): string {
  return `This will change the deadline of ${n} open ${n === 1 ? "ticket" : "tickets"}. Resolved tickets keep their recorded results.`;
}

/**
 * Save flow for a calendar, holiday or policy change: ask the server what it would do
 * (`preview`), and only when open tickets would move, ask the Admin first; then `apply`.
 * Render `{dialog}` once.
 */
export function useAffectedConfirm() {
  const { ask, dialog } = useConfirm();
  const check = (
    preview: () => Promise<SlaSettings>,
    apply: () => void,
    onError: (e: unknown) => void,
  ) => {
    preview().then((r) => {
      const n = r.affected_open_tickets ?? 0;
      if (n > 0) {
        ask({
          title: "Apply this change?",
          message: affectedMessage(n),
          confirmLabel: "Apply",
          tone: "warning",
          run: apply,
        });
      } else {
        apply();
      }
    }, onError);
  };
  return { check, dialog };
}
