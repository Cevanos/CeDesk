"use client";

import { Lightbulb } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button, Card } from "@/components/ui/primitives";
import { ReplayDialog } from "@/components/workspace/replay-dialog";
import {
  useAcceptRuleSuggestion,
  useDismissRuleSuggestion,
  useRuleSuggestions,
  useTriageIntents,
} from "@/hooks/ai/triage";
import type { RuleDraft } from "@/hooks/workspace/automation";
import { ApiError } from "@/lib/api/client";
import type { RuleSuggestion } from "@/lib/api/triage-types";
import { intentLabel, ruleSuggestionText } from "@/lib/triage";

/**
 * "Suggested rules": CeDesk looks once a week at what people changed after AI Triage and offers
 * a rule for patterns it sees often. CeDesk's own logic, so it is not labelled as AI.
 * Nothing changes until someone accepts; an accepted rule starts switched off.
 */
export function RuleSuggestions({ onAccepted }: { onAccepted: (ruleId: string) => void }) {
  const q = useRuleSuggestions();
  const intents = useTriageIntents();
  const accept = useAcceptRuleSuggestion();
  const dismiss = useDismissRuleSuggestion();
  const [trying, setTrying] = useState<RuleSuggestion | null>(null);
  const [turnOn, setTurnOn] = useState<Record<string, boolean>>({});

  const rows = q.data ?? [];
  // No permission, nothing suggested, or still loading: no empty heading.
  if (!rows.length) return null;

  const stale = (e: unknown) => {
    if (e instanceof ApiError && (e.status === 409 || e.status === 404)) {
      toast.message("Already done by someone else");
      q.refetch();
      return true;
    }
    return false;
  };

  return (
    <Card className="mb-4 p-4">
      {trying && (
        <ReplayDialog
          title={trying.rule.name}
          target={{ kind: "draft", draft: trying.rule as RuleDraft }}
          onClose={() => setTrying(null)}
        />
      )}
      <h3 className="mb-0.5 flex items-center gap-2 text-sm font-semibold">
        <Lightbulb className="size-4 text-muted-foreground" aria-hidden /> Suggested rules
      </h3>
      <p className="mb-2 text-xs text-muted-foreground">
        Found by looking at what people changed after AI Triage in the last 90 days.
      </p>
      <ul className="divide-y divide-border">
        {rows.map((s) => {
          const t = ruleSuggestionText(s, intentLabel(s.intent, intents.data));
          const on = turnOn[s.id] === true;
          return (
            <li key={s.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-2.5">
              <div className="min-w-0 flex-1 basis-64">
                <p className="text-sm font-medium">{t.when}</p>
                <p className="text-xs text-muted-foreground">{t.evidence}</p>
              </div>
              <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  className="accent-[var(--primary)]"
                  checked={on}
                  onChange={(e) => setTurnOn((m) => ({ ...m, [s.id]: e.target.checked }))}
                />
                Switch on
              </label>
              <span className="flex gap-1.5">
                <Button size="sm" variant="outline" onClick={() => setTrying(s)}>
                  Try it
                </Button>
                <Button
                  size="sm"
                  loading={accept.isPending && accept.variables?.id === s.id}
                  disabled={accept.isPending || dismiss.isPending}
                  onClick={() =>
                    accept.mutate(
                      { id: s.id, enabled: on },
                      {
                        onSuccess: (r) => {
                          toast.success(r.enabled ? "Rule created" : "Created, switched off");
                          onAccepted(r.rule_id);
                        },
                        onError: (e) => {
                          if (!stale(e))
                            toast.error(e instanceof ApiError ? e.userMessage : "Couldn't accept");
                        },
                      },
                    )
                  }
                >
                  Accept
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  loading={dismiss.isPending && dismiss.variables === s.id}
                  disabled={accept.isPending || dismiss.isPending}
                  onClick={() =>
                    dismiss.mutate(s.id, {
                      onError: (e) => {
                        if (!stale(e))
                          toast.error(e instanceof ApiError ? e.userMessage : "Couldn't dismiss");
                      },
                    })
                  }
                >
                  Dismiss
                </Button>
              </span>
            </li>
          );
        })}
      </ul>
    </Card>
  );
}
