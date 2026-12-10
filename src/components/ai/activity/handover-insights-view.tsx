"use client";

import Link from "next/link";
import { useState } from "react";

import { AiBadge } from "@/components/ui/ai";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  Select,
  Skeleton,
} from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import { useDismissInsight, useHandoverInsights, useSendInsight } from "@/hooks/ai/content";
import { aiError } from "@/lib/ai";
import type { HandoverInsight } from "@/lib/api/ai-types";
import { ApiError } from "@/lib/api/client";

/** The last `n` Mondays (UTC), newest first, as YYYY-MM-DD. */
export function recentMondays(n = 12, now = new Date()): string[] {
  const d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
  d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
  return Array.from({ length: n }, (_, i) => {
    const m = new Date(d);
    m.setUTCDate(d.getUTCDate() - 7 * i);
    return m.toISOString().slice(0, 10);
  });
}

export function HandoverInsightsView() {
  const [week, setWeek] = useState("");
  const q = useHandoverInsights(week);
  const mondays = recentMondays();
  const shown = week || q.data?.week || "";
  const options = [
    { value: "", label: "Newest week" },
    ...mondays.map((m) => ({ value: m, label: `Week of ${m}` })),
  ];

  return (
    <div>
      <div className="mb-4 w-56">
        <Field
          label="Week"
          htmlFor="ai-handover-week"
          hint={shown ? `Showing the week of ${shown}` : undefined}
        >
          <Select
            id="ai-handover-week"
            value={week}
            options={options}
            onChange={(e) => setWeek(e.target.value)}
          />
        </Field>
      </div>
      {q.isPending ? (
        <Skeleton className="h-40" />
      ) : q.isError ? (
        <LoadError error={q.error} />
      ) : q.data.items.length === 0 ? (
        <Card>
          <EmptyState title="No handovers this week">
            When the AI hands tickets to people, the common reasons are grouped here.
          </EmptyState>
        </Card>
      ) : (
        <ul className="space-y-3">
          {[...q.data.items]
            .sort((a, b) => b.count - a.count)
            .map((i) => (
              <InsightCard key={i.id} i={i} />
            ))}
        </ul>
      )}
    </div>
  );
}

function InsightCard({ i }: { i: HandoverInsight }) {
  const send = useSendInsight();
  const dismiss = useDismissInsight();
  const [message, setMessage] = useState<string | null>(null);
  const [sent, setSent] = useState(false);

  const isSent = sent || !!i.sent_at || !!i.cevanos_suggestion_id || i.state === "sent";
  const isDismissed = i.state === "dismissed";
  const title = i.topic || i.reason || "Handover";

  const fail = (e: unknown) =>
    setMessage(
      e instanceof ApiError && e.status === 409
        ? e.code === "dismissed" || i.state === "dismissed"
          ? "This insight was dismissed."
          : e.message ||
            "This can't be done: it is dismissed, was already sent, or has no suggestion."
        : aiError(e),
    );

  return (
    <li>
      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold">{title}</h3>
          {i.topic && i.reason && <Badge>{i.reason}</Badge>}
          <Badge tone="primary">{i.count} handed over</Badge>
          {isSent && <Badge tone="success">Sent</Badge>}
          {isDismissed && <Badge>Dismissed</Badge>}
        </div>
        {i.examples && i.examples.length > 0 && (
          <p className="text-xs text-muted-foreground">
            Examples:{" "}
            {i.examples.map((t, n) => (
              <span key={t.ticket_id}>
                {n > 0 && ", "}
                <Link href={`/tickets/${t.ticket_id}`} className="text-primary hover:underline">
                  {t.label ?? t.subject ?? t.ticket_id}
                </Link>
              </span>
            ))}
          </p>
        )}
        {i.suggestion ? (
          <div className="ai-frame rounded-lg p-3 text-sm">
            <AiBadge>Cevanos suggests</AiBadge>
            <p className="mt-1.5 whitespace-pre-wrap">{i.suggestion}</p>
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">No suggestion from Cevanos for this one.</p>
        )}
        {message && (
          <p role="alert" className="text-xs text-danger">
            {message}
          </p>
        )}
        {!isDismissed && !isSent && (
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              loading={send.isPending}
              onClick={() =>
                send.mutate(i.id, {
                  onSuccess: () => {
                    setSent(true);
                    setMessage(null);
                  },
                  onError: fail,
                })
              }
            >
              Send to Cevanos
            </Button>
            <Button
              size="sm"
              variant="outline"
              loading={dismiss.isPending}
              onClick={() =>
                dismiss.mutate(i.id, { onSuccess: () => setMessage(null), onError: fail })
              }
            >
              Dismiss
            </Button>
          </div>
        )}
      </Card>
    </li>
  );
}
