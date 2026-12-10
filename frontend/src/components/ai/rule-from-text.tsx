"use client";

import { Sparkles } from "lucide-react";
import { useState } from "react";

import { AiGate } from "@/components/ai/gate";
import { AiBadge } from "@/components/ui/ai";
import { Button, Textarea } from "@/components/ui/primitives";
import { IncludeResolvedToggle } from "@/components/workspace/include-resolved-toggle";
import { Problems } from "@/components/workspace/list-shared";
import { ReplayBody } from "@/components/workspace/replay-page";
import { useRuleFromText } from "@/hooks/ai/content";
import { useReplay } from "@/hooks/workspace/replays";
import { aiError } from "@/lib/ai";
import type { RuleFromText as RuleFromTextResult } from "@/lib/api/ai-types";
import type { Rule } from "@/lib/api/types";

const MAX = 500;

/** Replay results made for the draft rule; polls until it is done. */
function ReplayResults({ id, note }: { id: string; note?: string | null }) {
  const q = useReplay(id);
  return (
    <div className="mt-3 rounded-lg border border-border p-3">
      <p className="mb-2 text-xs font-medium text-foreground-2">
        How it would have worked on past tickets
      </p>
      {note && <p className="mb-2 text-xs text-muted-foreground">{note}</p>}
      {q.isPending ? (
        <p className="text-xs text-muted-foreground">Checking past tickets…</p>
      ) : q.isError ? (
        <p className="text-xs text-muted-foreground">The replay results are not available.</p>
      ) : (
        <ReplayBody r={q.data} embedded />
      )}
    </div>
  );
}

/**
 * "Describe the rule": the AI turns plain words into a rule. Nothing is saved; the person opens
 * the normal editor pre-filled with the proposal and saves from there.
 */
export function RuleFromText({ onOpenEditor }: { onOpenEditor: (rule: Partial<Rule>) => void }) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string>();
  const [includeResolved, setIncludeResolved] = useState(false);
  const ask = useRuleFromText();
  const res: RuleFromTextResult | undefined = ask.data;

  const run = () => {
    setError(undefined);
    ask.mutate(
      { text: text.trim(), include_resolved: includeResolved },
      { onError: (e) => setError(aiError(e)) },
    );
  };

  return (
    <AiGate feature="nl_rules">
      <div className="mb-4 rounded-xl border border-border bg-surface p-3">
        <label
          htmlFor="rule-from-text"
          className="mb-1.5 flex items-center gap-2 text-sm font-medium"
        >
          <Sparkles className="size-4 text-primary" aria-hidden /> Describe the rule
          <AiBadge>AI</AiBadge>
        </label>
        <Textarea
          id="rule-from-text"
          rows={2}
          maxLength={MAX}
          value={text}
          placeholder="For example: when a new ticket mentions refund, set the team to Billing"
          onChange={(e) => setText(e.target.value)}
        />
        <div className="mt-3">
          <IncludeResolvedToggle value={includeResolved} onChange={setIncludeResolved} />
        </div>
        <div className="mt-2 flex items-center justify-between gap-2">
          <span className="text-xs text-muted-foreground">
            {text.length}/{MAX}. Nothing is saved until you save it in the editor.
          </span>
          <Button size="sm" onClick={run} loading={ask.isPending} disabled={!text.trim()}>
            Draft the rule
          </Button>
        </div>
        {error && (
          <p role="alert" className="mt-2 rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">
            {error}
          </p>
        )}
        {res && (
          <div className="mt-3">
            {res.explanation && <p className="text-sm">{res.explanation}</p>}
            {!res.rule && !res.explanation && (
              <p className="text-sm text-muted-foreground">
                Couldn&apos;t turn that into a rule. Try describing it differently.
              </p>
            )}
            <Problems items={[...(res.unsure ?? []), ...(res.problems ?? [])]} />
            {res.replay_id && <ReplayResults id={res.replay_id} note={res.replay_note} />}
            {res.rule && (
              <div className="mt-3 flex justify-end">
                <Button
                  size="sm"
                  onClick={() => {
                    const { id: _id, ...rest } = res.rule as Record<string, unknown>;
                    void _id;
                    onOpenEditor(rest as Partial<Rule>);
                  }}
                >
                  Open in the rule editor
                </Button>
              </div>
            )}
          </div>
        )}
      </div>
    </AiGate>
  );
}
