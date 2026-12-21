"use client";

import { ChevronDown, ListChecks } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Badge, Button, Card } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useBringRulesOver } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type {
  RuleImportItem,
  RuleImportReport,
  RuleKind,
  RuleOutcome,
} from "@/lib/api/zendesk-rules-types";

const GROUPS: { outcomes: RuleOutcome[]; title: (saved: boolean) => string; meaning: string }[] = [
  {
    outcomes: ["would_create", "draft_created"],
    title: (saved) => (saved ? "Saved as drafts" : "Would be saved as drafts"),
    meaning: "A Sandbox draft. Always saved switched off.",
  },
  {
    outcomes: ["already_exists"],
    title: () => "Already there",
    meaning: "A rule with that name is already in the Sandbox or live. Running this again is safe.",
  },
  {
    outcomes: ["cannot_convert"],
    title: () => "Can’t be converted",
    meaning: "CeDesk can’t express these exactly, so nothing was written for them.",
  },
  {
    outcomes: ["no_room"],
    title: () => "No room",
    meaning: "The Sandbox holds at most 100 rules.",
  },
  {
    outcomes: ["report_only"],
    title: () => "Described only",
    meaning: "Automations and SLA policies are described here, not converted.",
  },
];

const KIND_LABEL: Record<RuleKind, string> = {
  trigger: "Trigger",
  automation: "Automation",
  sla_policy: "SLA policy",
  ticket_creation: "Ticket creation",
  hourly: "Hourly",
  ticket_update: "Ticket update",
  workflow: "Workflow",
};

/** The "Bring rules over" button on a connected Zendesk source, and the report it opens. */
export function ZendeskRules({ connectionId }: { connectionId: string }) {
  const run = useBringRulesOver(connectionId);
  const [error, setError] = useState<string | null>(null);
  const report = run.data;

  const go = (preview: boolean) => {
    setError(null);
    run.mutate(preview, {
      onError: (e) =>
        setError(e instanceof ApiError ? e.userMessage : "Couldn’t read the rules from Zendesk."),
    });
  };

  return (
    <Card className="space-y-4 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-xl">
          <h4 className="text-sm font-semibold">Bring rules over</h4>
          <p className="mt-1 text-sm text-muted-foreground">
            Turn this Zendesk account’s triggers into Sandbox drafts. This is separate from the
            import below. Nothing is saved until you choose to.
          </p>
        </div>
        {!report && (
          <Button variant="outline" loading={run.isPending} onClick={() => go(true)}>
            <ListChecks className="size-4" /> Bring rules over
          </Button>
        )}
      </div>
      <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer font-medium text-foreground-2">What converts</summary>
        <ul className="mt-2 list-disc space-y-1 pl-5">
          <li>
            Triggers that run <strong>when a ticket is created</strong>, or{" "}
            <strong>when the requester replies publicly</strong>.
          </li>
          <li>
            Conditions on words in the subject or comments, channel, status and requester fields.
          </li>
          <li>
            Actions: set status, priority, tags (add), team and type, and email the requester.
          </li>
          <li>
            Refused with a reason: priority, tag, group, assignee or organisation conditions; “set
            tags” (it replaces tags) and “remove tags”; notifications to anyone but the requester;
            webhooks; triggers that fire on every update; triggers using both “all” and “any”.
          </li>
        </ul>
      </details>

      <FormError message={error ?? undefined} />

      {report && (
        <Report
          report={report}
          busy={run.isPending}
          onSave={() => go(false)}
          onRefresh={() => go(true)}
        />
      )}
    </Card>
  );
}

function Report({
  report,
  busy,
  onSave,
  onRefresh,
}: {
  report: RuleImportReport;
  busy: boolean;
  onSave: () => void;
  onRefresh: () => void;
}) {
  const saved = !report.preview;
  const creatable = report.totals.would_create;
  const sla = report.items.filter((i) => i.kind === "sla_policy");
  const rest = report.items.filter((i) => i.kind !== "sla_policy");

  return (
    <div className="space-y-4" aria-live="polite">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-surface-2 p-3">
        <p className="text-sm font-medium">
          {saved ? "Drafts saved." : "Preview: nothing has been saved."}
        </p>
        {saved ? (
          <Button size="sm" variant="outline" loading={busy} onClick={onRefresh}>
            Check again
          </Button>
        ) : (
          <Button size="sm" disabled={creatable === 0} loading={busy} onClick={onSave}>
            Save as drafts{creatable ? ` (${creatable})` : ""}
          </Button>
        )}
      </div>
      {!saved && (
        <p className="text-xs text-muted-foreground">
          This is a snapshot. If the Sandbox changes before you save, the names or results can
          differ. The answer after saving is the one to trust.
        </p>
      )}

      {saved && (
        <div className="rounded-lg border border-primary/25 bg-primary-soft p-3 text-sm text-primary-ink">
          <p className="font-medium">What to do next</p>
          <p className="mt-1">
            Drafts are saved <strong>switched off</strong> in the Sandbox. Open the{" "}
            <Link href="/settings/sandbox" className="font-semibold underline">
              Sandbox
            </Link>
            , switch on the drafts you want, run Replay on past tickets, then Deploy.
          </p>
        </div>
      )}

      {report.sla_note && <p className="text-sm text-muted-foreground">{report.sla_note}</p>}

      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {GROUPS.map((g) => {
          const n = g.outcomes.reduce((a, o) => a + report.totals[o], 0);
          return (
            <div key={g.outcomes.join()} className="rounded-lg bg-surface-2 p-3">
              <dt className="text-xs text-muted-foreground">{g.title(saved)}</dt>
              <dd className="text-lg font-semibold tabular-nums">{n}</dd>
            </div>
          );
        })}
      </dl>

      {GROUPS.map((g) => {
        const items = rest.filter((i) => g.outcomes.includes(i.outcome));
        if (items.length === 0) return null;
        return (
          <section key={g.outcomes.join()} className="space-y-2">
            <div>
              <h5 className="text-sm font-semibold">
                {g.title(saved)} <span className="text-muted-foreground">({items.length})</span>
              </h5>
              <p className="text-xs text-muted-foreground">{g.meaning}</p>
            </div>
            <ul className="divide-y divide-border rounded-lg border border-border">
              {items.map((i) => (
                <ItemRow key={`${i.kind}-${i.source_id}`} item={i} />
              ))}
            </ul>
          </section>
        );
      })}

      {sla.length > 0 && (
        <section className="space-y-2">
          <div>
            <h5 className="text-sm font-semibold">
              SLA policies <span className="text-muted-foreground">({sla.length})</span>
            </h5>
            <p className="text-xs text-muted-foreground">
              Suggested values to set yourself in{" "}
              <Link href="/settings/sla" className="font-medium text-primary-ink underline">
                SLA settings
              </Link>
              . Its preview shows the impact before you save.
            </p>
          </div>
          <ul className="divide-y divide-border rounded-lg border border-border">
            {sla.map((i) => (
              <ItemRow key={`${i.kind}-${i.source_id}`} item={i} />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function ItemRow({ item }: { item: RuleImportItem }) {
  const hasMore =
    item.reasons.length + item.notes.length + item.lines.length > 0 ||
    !!item.hint ||
    (item.outcome === "draft_created" && !item.can_replay);
  const head = (
    <>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium">{item.title}</span>
        {item.name && item.name !== item.title && (
          <span className="block truncate text-xs text-muted-foreground">
            Saved as “{item.name}”
          </span>
        )}
      </span>
      <Badge>{KIND_LABEL[item.kind]}</Badge>
      {!item.active && <Badge tone="warning">inactive in Zendesk</Badge>}
    </>
  );
  if (!hasMore) return <li className="flex items-center gap-2 px-3 py-2">{head}</li>;
  return (
    <li>
      <details className="group">
        <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 [&::-webkit-details-marker]:hidden">
          {head}
          <ChevronDown
            className="size-4 flex-none text-muted-foreground transition-transform group-open:rotate-180"
            aria-hidden
          />
        </summary>
        <div className="space-y-2 px-3 pb-3 text-xs">
          <List title="Why" items={item.reasons} />
          <List title="Note" items={item.notes} />
          <List
            title={item.kind === "sla_policy" ? "Suggested values" : "What it does"}
            items={item.lines}
          />
          {item.hint && <p className="text-muted-foreground">{item.hint}</p>}
          {item.outcome === "draft_created" && !item.can_replay && (
            <p className="text-muted-foreground">
              Replay tests rules for new tickets only, so test this one another way.
            </p>
          )}
        </div>
      </details>
    </li>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div>
      <p className="font-medium text-foreground-2">{title}</p>
      <ul className="mt-0.5 list-disc space-y-0.5 pl-5 text-muted-foreground">
        {items.map((t, n) => (
          <li key={n}>{t}</li>
        ))}
      </ul>
    </div>
  );
}
