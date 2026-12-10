"use client";

import { Plus, Siren } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { Dialog } from "@/components/ui/overlay";
import { PageContainer, PageHeader } from "@/components/ui/page-header";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  Input,
  Select,
  Skeleton,
} from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import { useCurrentUser } from "@/hooks/use-auth";
import { useAgents, useTeams } from "@/hooks/use-workspace";
import { useCreateIncident, useIncidents, useSuggestedCount } from "@/hooks/workspace/incidents";
import { ApiError } from "@/lib/api/client";
import type { Incident, IncidentState } from "@/lib/api/differentiator-types";
import { cn, formatDateTime } from "@/lib/utils";

const TABS: { id: IncidentState; label: string }[] = [
  { id: "suggested", label: "Suggested" },
  { id: "open", label: "Open" },
  { id: "resolved", label: "Resolved" },
  { id: "dismissed", label: "Dismissed" },
];

export const INCIDENT_TONE: Record<IncidentState, "info" | "warning" | "success" | "neutral"> = {
  suggested: "info",
  open: "warning",
  resolved: "success",
  dismissed: "neutral",
};

export function IncidentsView() {
  const { perms } = useCurrentUser();
  const allowed = perms.assignOthers; // Supervisors and Admins
  const params = useSearchParams();
  const router = useRouter();
  const initial = TABS.find((t) => t.id === params.get("state"))?.id ?? "open";
  const [tab, setTab] = useState<IncidentState>(initial);
  const [creating, setCreating] = useState(false);
  const q = useIncidents(tab, allowed);
  const suggested = useSuggestedCount(allowed);

  if (!allowed) {
    return (
      <PageContainer>
        <EmptyState title="Incidents are for Supervisors and Admins" />
      </PageContainer>
    );
  }
  const rows = q.data?.pages.flatMap((p) => p.incidents) ?? [];

  return (
    <PageContainer>
      <PageHeader
        icon={Siren}
        title="Incidents"
        description="Many tickets about the same problem, handled together. One update reaches every customer."
        actions={
          <Button onClick={() => setCreating(true)}>
            <Plus className="size-4" /> New incident
          </Button>
        }
      />

      <div
        role="tablist"
        aria-label="Incident state"
        className="mt-5 inline-flex gap-1 rounded-xl border border-border bg-surface-2 p-1"
      >
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => {
              setTab(t.id);
              router.replace(`/incidents?state=${t.id}`, { scroll: false });
            }}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[13px] font-semibold",
              tab === t.id
                ? "bg-surface text-foreground shadow-card ring-1 ring-border"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {t.label}
            {t.id === "suggested" && !!suggested.data && (
              <Badge tone="solidDanger">{suggested.data}</Badge>
            )}
          </button>
        ))}
      </div>

      <div className="mt-4">
        {q.isPending ? (
          <Skeleton className="h-40" />
        ) : q.isError ? (
          <LoadError error={q.error} />
        ) : rows.length === 0 ? (
          <Card>
            <EmptyState icon={<Siren className="size-6" />} title={`No ${tab} incidents`}>
              {tab === "suggested"
                ? "When many tickets share a topic or tag in a short time, CeDesk suggests an incident here."
                : "Nothing to show here."}
            </EmptyState>
          </Card>
        ) : (
          <Card className="overflow-hidden">
            <ul className="divide-y divide-border">
              {rows.map((i) => (
                <IncidentRow key={i.id} i={i} />
              ))}
            </ul>
          </Card>
        )}
        {q.hasNextPage && (
          <div className="mt-3 text-center">
            <Button
              variant="outline"
              loading={q.isFetchingNextPage}
              onClick={() => q.fetchNextPage()}
            >
              Load more
            </Button>
          </div>
        )}
      </div>

      <Dialog open={creating} onClose={() => setCreating(false)} title="New incident">
        {creating && <NewIncident onClose={() => setCreating(false)} />}
      </Dialog>
    </PageContainer>
  );
}

function IncidentRow({ i }: { i: Incident }) {
  return (
    <li>
      <Link
        href={`/incidents/${encodeURIComponent(i.id)}`}
        className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-3 hover:bg-surface-2"
      >
        <span className="font-mono text-xs font-semibold text-muted-foreground">{i.label}</span>
        <span className="min-w-0 flex-1 basis-48 text-sm font-medium wrap-break-word">
          {i.title}
        </span>
        <Badge tone={INCIDENT_TONE[i.state]}>{i.state}</Badge>
        <span className="text-xs text-muted-foreground">
          {i.open_ticket_count ?? i.ticket_count} open / {i.ticket_count} tickets
        </span>
        <span className="basis-full text-xs text-subtle-foreground">
          {[
            i.owner?.name && `Owner ${i.owner.name}`,
            i.team?.name,
            i.created_by_name ? `By ${i.created_by_name}` : "Found by CeDesk",
            i.created_at && formatDateTime(i.created_at),
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
      </Link>
    </li>
  );
}

function NewIncident({ onClose }: { onClose: () => void }) {
  const create = useCreateIncident();
  const router = useRouter();
  const teams = useTeams();
  const agents = useAgents();
  const [title, setTitle] = useState("");
  const [ids, setIds] = useState("");
  const [kind, setKind] = useState<"" | "topic" | "tag">("");
  const [value, setValue] = useState("");
  const [owner, setOwner] = useState("");
  const [team, setTeam] = useState("");
  const [err, setErr] = useState<string>();

  const submit = () => {
    setErr(undefined);
    if (!title.trim()) return setErr("Give the incident a title.");
    if (kind && !value.trim()) return setErr("Add the topic or tag to follow.");
    const ticket_ids = ids
      .split(/[\s,]+/)
      .map((x) => x.trim())
      .filter(Boolean);
    create.mutate(
      {
        title: title.trim(),
        ticket_ids: ticket_ids.length ? ticket_ids : undefined,
        owner_id: owner || undefined,
        team_id: team || undefined,
        ...(kind ? { kind, value: value.trim() } : {}),
      },
      {
        onSuccess: (inc) => {
          toast.success(`${inc.label} created`);
          onClose();
          router.push(`/incidents/${encodeURIComponent(inc.id)}`);
        },
        onError: (e) => setErr(e instanceof ApiError ? e.userMessage : "Couldn't create it"),
      },
    );
  };

  return (
    <form
      noValidate
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <Field label="Title" htmlFor="inc-title">
        <Input
          id="inc-title"
          value={title}
          maxLength={200}
          onChange={(e) => setTitle(e.target.value)}
        />
      </Field>
      <Field
        label="Ticket IDs (optional)"
        htmlFor="inc-ids"
        hint="Separate with spaces or commas. A ticket can be in one open incident only."
      >
        <Input id="inc-ids" value={ids} onChange={(e) => setIds(e.target.value)} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Follow a…" htmlFor="inc-kind" hint="New matching tickets join by themselves.">
          <Select
            id="inc-kind"
            value={kind}
            onChange={(e) => setKind(e.target.value as "" | "topic" | "tag")}
            options={[
              { value: "", label: "Nothing" },
              { value: "topic", label: "Topic" },
              { value: "tag", label: "Tag" },
            ]}
          />
        </Field>
        <Field label="Value" htmlFor="inc-value">
          <Input
            id="inc-value"
            disabled={!kind}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
        </Field>
        <Field label="Owner" htmlFor="inc-owner">
          <Select
            id="inc-owner"
            value={owner}
            onChange={(e) => setOwner(e.target.value)}
            options={[
              { value: "", label: "Nobody" },
              ...(agents.data ?? []).map((a) => ({ value: a.member_id, label: a.name })),
            ]}
          />
        </Field>
        <Field label="Team" htmlFor="inc-team">
          <Select
            id="inc-team"
            value={team}
            onChange={(e) => setTeam(e.target.value)}
            options={[
              { value: "", label: "None" },
              ...(teams.data ?? []).map((t) => ({ value: t.id, label: t.name })),
            ]}
          />
        </Field>
      </div>
      {err && (
        <p role="alert" className="text-sm text-danger">
          {err}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" loading={create.isPending}>
          Create incident
        </Button>
      </div>
    </form>
  );
}
