"use client";

import { ChevronDown, ChevronRight } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { AiDisabledNote, AiGate } from "@/components/ai/gate";
import { AiBadge } from "@/components/ui/ai";
import { Button, Card, Skeleton } from "@/components/ui/primitives";
import { useBriefing, useRunBriefingAction } from "@/hooks/ai/work";
import { aiError } from "@/lib/ai";
import type { Briefing, BriefingAction, BriefingItem } from "@/lib/api/ai-types";

const STORE = "cdesk.briefing.collapsed";

const COUNTERS: [keyof NonNullable<Briefing["since"]>, string][] = [
  ["handled", "handled"],
  ["solved_alone", "solved alone"],
  ["handed_over", "handed over"],
  ["drafts_ready", "drafts ready"],
  ["auto_actions", "automatic actions"],
  ["undone", "undone"],
];

/** The "Today" briefing: the AI sentence, what happened since, and what needs you. */
export function BriefingCard({ teamId }: { teamId?: string }) {
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(STORE) === "1";
    } catch {
      return false;
    }
  });
  const toggle = () => {
    const next = !collapsed;
    setCollapsed(next);
    try {
      localStorage.setItem(STORE, next ? "1" : "0");
    } catch {
      /* private mode: stays per session */
    }
  };

  return (
    <AiGate feature="briefing" fallback={(r) => <AiDisabledNote reason={r} className="mb-4" />}>
      <Card className="mb-4 p-4">
        <button
          type="button"
          onClick={toggle}
          aria-expanded={!collapsed}
          className="flex w-full items-center gap-2 text-left text-sm font-semibold"
        >
          {collapsed ? (
            <ChevronRight className="size-4" aria-hidden />
          ) : (
            <ChevronDown className="size-4" aria-hidden />
          )}
          Today
          <AiBadge>AI</AiBadge>
        </button>
        {!collapsed && <BriefingBody teamId={teamId} />}
      </Card>
    </AiGate>
  );
}

function BriefingBody({ teamId }: { teamId?: string }) {
  const q = useBriefing(teamId);
  const run = useRunBriefingAction();
  const [done, setDone] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  if (q.isPending) return <Skeleton className="mt-3 h-16" />;
  if (q.isError)
    return (
      <p role="alert" className="mt-3 text-sm text-danger">
        {aiError(q.error)}
      </p>
    );

  const first = q.data.pages[0];
  const items: BriefingItem[] = q.data.pages.flatMap((p) => p.needs_you ?? []);
  const since = first?.since ?? {};
  const counters = COUNTERS.filter(([k]) => typeof since[k] === "number");

  const act = (item: BriefingItem, a: BriefingAction) => {
    setError(null);
    run.mutate(
      { method: a.method, path: a.path },
      {
        onSuccess: () => setDone((d) => ({ ...d, [item.id]: a.label })),
        onError: (e) => setError(aiError(e)),
      },
    );
  };

  return (
    <div className="mt-3 space-y-3">
      {first?.summary && <p className="text-sm text-foreground-2">{first.summary}</p>}
      {counters.length > 0 && (
        <ul aria-label="Since you were last here" className="flex flex-wrap gap-x-4 gap-y-1">
          {counters.map(([k, label]) => (
            <li key={k} className="text-xs text-muted-foreground">
              <span className="font-semibold text-foreground">{since[k]}</span> {label}
            </li>
          ))}
        </ul>
      )}
      <div>
        <h3 className="mb-1 text-xs font-semibold tracking-wide text-muted-foreground uppercase">
          Needs you
        </h3>
        {items.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nothing needs you right now.</p>
        ) : (
          <ul className="divide-y divide-border">
            {items.map((item) => (
              <li
                key={`${item.kind}-${item.id}`}
                className="flex flex-wrap items-center gap-2 py-2"
              >
                <div className="min-w-0 flex-1">
                  {item.ticket_id ? (
                    <Link
                      href={`/tickets/${item.ticket_id}`}
                      className="text-sm font-medium hover:underline"
                    >
                      {item.title}
                    </Link>
                  ) : (
                    <span className="text-sm font-medium">{item.title}</span>
                  )}
                  {item.why && <p className="text-xs text-muted-foreground">{item.why}</p>}
                </div>
                {done[item.id] ? (
                  <span className="text-xs text-muted-foreground">Done: {done[item.id]}</span>
                ) : (
                  (item.actions ?? []).map((a) => (
                    <Button
                      key={a.label}
                      size="sm"
                      variant="secondary"
                      disabled={run.isPending}
                      onClick={() => act(item, a)}
                    >
                      {a.label}
                    </Button>
                  ))
                )}
              </li>
            ))}
          </ul>
        )}
        {error && (
          <p role="alert" className="mt-2 text-xs text-danger">
            {error}
          </p>
        )}
        {q.hasNextPage && (
          <Button
            size="sm"
            variant="ghost"
            className="mt-2"
            disabled={q.isFetchingNextPage}
            onClick={() => q.fetchNextPage()}
          >
            Load more
          </Button>
        )}
      </div>
    </div>
  );
}
