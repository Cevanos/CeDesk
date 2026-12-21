"use client";

import {
  ArrowLeft,
  Building2,
  CheckCircle2,
  Clock,
  Inbox,
  Plus,
  Trash2,
  Users,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { AddMembersDialog, CompanyNameEditor } from "@/components/companies/company-dialogs";
import { PriorityBadge, StatusBadge } from "@/components/tickets/badges";
import { useConfirm } from "@/components/ui/confirm";
import { InfiniteScroll } from "@/components/ui/infinite-scroll";
import { PageContainer } from "@/components/ui/page-header";
import { Button, Card, EmptyState, Skeleton } from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import { useCurrentUser } from "@/hooks/use-auth";
import {
  useCompany,
  useCompanyMembers,
  useCompanyTickets,
  useDeleteCompany,
  useRemoveCompanyMember,
} from "@/hooks/use-companies";
import { ApiError } from "@/lib/api/client";
import type { Company } from "@/lib/api/companies-types";
import { cn, initials, timeAgo } from "@/lib/utils";

type Tab = "members" | "tickets";

function Stat({
  icon: Icon,
  label,
  value,
  tone,
}: {
  icon: typeof Users;
  label: string;
  value: number;
  tone: string;
}) {
  return (
    <Card className="p-4">
      <div className="flex items-center gap-3">
        <span className={cn("grid size-10 flex-none place-items-center rounded-xl", tone)}>
          <Icon className="size-[18px]" aria-hidden />
        </span>
        <div>
          <p className="text-[11px] font-medium tracking-wider text-subtle-foreground uppercase">
            {label}
          </p>
          <p className="text-lg leading-tight font-semibold tabular-nums">{value}</p>
        </div>
      </div>
    </Card>
  );
}

const showValue = (v: unknown): string =>
  Array.isArray(v) ? v.join(", ") : typeof v === "boolean" ? (v ? "Yes" : "No") : String(v ?? "");

/** Domains, description and custom values that an import filled in. Nothing here if empty. */
export function CompanyDetails({ company: c }: { company: Company }) {
  const attrs = Object.entries(c.attributes ?? {}).filter(([, v]) => showValue(v) !== "");
  const domains = c.domains ?? [];
  if (domains.length === 0 && !c.description && attrs.length === 0) return null;
  return (
    <Card className="mt-4 space-y-3 p-4">
      {domains.length > 0 && (
        <ul aria-label="Domains" className="flex flex-wrap gap-1.5">
          {domains.map((d) => (
            <li key={d} className="rounded-full bg-surface-2 px-2.5 py-0.5 text-xs font-medium">
              {d}
            </li>
          ))}
        </ul>
      )}
      {c.description && (
        <p className="text-sm whitespace-pre-line text-muted-foreground">{c.description}</p>
      )}
      {attrs.length > 0 && (
        <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
          {attrs.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-muted-foreground">{k}</dt>
              <dd className="break-words">{showValue(v)}</dd>
            </div>
          ))}
        </dl>
      )}
    </Card>
  );
}

export function CompanyView({ id }: { id: string }) {
  const router = useRouter();
  const { perms } = useCurrentUser();
  const canAdmin = perms.manageSettings;
  const canEdit = perms.editTicket;
  const company = useCompany(id);
  const [tab, setTab] = useState<Tab>("members");
  const [adding, setAdding] = useState(false);
  const del = useDeleteCompany(id);
  const { ask, dialog } = useConfirm();

  if (company.isPending) {
    return (
      <PageContainer size="narrow">
        <Skeleton className="h-32 rounded-2xl" />
        <Skeleton className="mt-4 h-60" />
      </PageContainer>
    );
  }
  if (company.isError) {
    return (
      <EmptyState title="Company not found">
        {company.error instanceof ApiError ? company.error.userMessage : "Please try again."}
      </EmptyState>
    );
  }
  const c = company.data;

  return (
    <PageContainer size="narrow">
      <Link
        href="/companies"
        className="mb-4 inline-flex items-center gap-1.5 rounded-full px-2 py-1 text-sm text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground"
      >
        <ArrowLeft className="size-4" aria-hidden /> Companies
      </Link>

      <Card className="rounded-2xl p-4 sm:p-6">
        <div className="flex flex-wrap items-center gap-3">
          <span
            aria-hidden
            className="grid size-12 flex-none place-items-center rounded-2xl bg-primary-soft text-primary-ink"
          >
            <Building2 className="size-6" />
          </span>
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
            <CompanyNameEditor key={c.name} company={c} canEdit={canAdmin} />
          </div>
          {canAdmin && (
            <Button
              variant="outline"
              onClick={() =>
                ask({
                  title: "Delete this company?",
                  message: "Its members are unlinked, not deleted. They keep all their tickets.",
                  detail: c.name,
                  confirmLabel: "Delete company",
                  run: () =>
                    del.mutateAsync().then(() => {
                      toast.success("Company deleted");
                      router.replace("/companies");
                    }),
                })
              }
            >
              <Trash2 className="size-4" aria-hidden /> Delete
            </Button>
          )}
        </div>
      </Card>
      {dialog}
      <CompanyDetails company={c} />

      <div className="mt-4 grid gap-3 sm:grid-cols-3">
        <Stat
          icon={Users}
          label="Members"
          value={c.member_count}
          tone="bg-primary-soft text-primary-ink"
        />
        <Stat
          icon={Inbox}
          label="Open tickets"
          value={c.open_tickets}
          tone="bg-info-soft text-info"
        />
        <Stat
          icon={CheckCircle2}
          label="Total tickets"
          value={c.total_tickets}
          tone="bg-success-soft text-success"
        />
      </div>
      <p className="mt-2 text-xs text-muted-foreground">
        Ticket numbers only count the tickets you are allowed to see, so they can differ from a
        colleague’s.
      </p>

      <div role="tablist" aria-label="Company" className="mt-6 flex gap-1 border-b border-border">
        {(["members", "tickets"] as const).map((t) => (
          <button
            key={t}
            type="button"
            role="tab"
            id={`cotab-${t}`}
            aria-selected={tab === t}
            aria-controls={`copanel-${t}`}
            onClick={() => setTab(t)}
            className={cn(
              "-mb-px border-b-2 px-3 py-2 text-sm font-medium capitalize transition-colors",
              tab === t
                ? "border-primary text-primary-ink"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {t}
          </button>
        ))}
      </div>

      <div role="tabpanel" id={`copanel-${tab}`} aria-labelledby={`cotab-${tab}`} className="mt-4">
        {tab === "members" ? (
          <Members id={id} canEdit={canEdit} onAdd={() => setAdding(true)} />
        ) : (
          <CompanyTickets id={id} />
        )}
      </div>
      <AddMembersDialog company={c} open={adding} onClose={() => setAdding(false)} />
    </PageContainer>
  );
}

function Members({ id, canEdit, onAdd }: { id: string; canEdit: boolean; onAdd: () => void }) {
  const q = useCompanyMembers(id);
  const remove = useRemoveCompanyMember(id);
  const { ask, dialog } = useConfirm();
  const members = q.data?.pages.flatMap((p) => p.members) ?? [];

  return (
    <>
      {canEdit && (
        <div className="mb-3 flex justify-end">
          <Button onClick={onAdd}>
            <Plus className="size-4" aria-hidden /> Add contacts
          </Button>
        </div>
      )}
      {q.isPending ? (
        <Skeleton className="h-40" />
      ) : q.isError ? (
        <LoadError error={q.error} />
      ) : members.length === 0 ? (
        <Card>
          <EmptyState icon={<Users className="size-6" />} title="No members yet">
            {canEdit ? "Add contacts to this company." : "You can't add contacts."}
          </EmptyState>
        </Card>
      ) : (
        <Card className="overflow-hidden rounded-2xl">
          <ul className="divide-y divide-border">
            {members.map((m) => (
              <li key={m.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <span
                  aria-hidden
                  className="grid size-9 flex-none place-items-center rounded-full bg-primary-soft text-xs font-bold text-primary-ink"
                >
                  {initials(m.name)}
                </span>
                <div className="min-w-0 flex-1 basis-48">
                  <Link
                    href={`/customers/${encodeURIComponent(m.id)}`}
                    className="block truncate font-medium hover:text-primary-ink hover:underline"
                  >
                    {m.name}
                  </Link>
                  <p className="truncate text-xs text-muted-foreground">{m.email}</p>
                </div>
                <span className="text-xs text-muted-foreground tabular-nums">
                  {m.open_ticket_count} open / {m.ticket_count} total
                </span>
                <span className="w-24 text-right text-xs text-subtle-foreground">
                  {m.last_activity_at ? timeAgo(m.last_activity_at) : "—"}
                </span>
                {canEdit && (
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Remove ${m.name} from this company`}
                    onClick={() =>
                      ask({
                        title: "Remove from company?",
                        message:
                          "The customer keeps their tickets. Only the link to this company is removed.",
                        detail: m.name,
                        confirmLabel: "Remove",
                        run: () =>
                          remove.mutateAsync(m.id).then(() => toast.success("Member removed")),
                      })
                    }
                  >
                    Remove
                  </Button>
                )}
              </li>
            ))}
          </ul>
          <InfiniteScroll query={q} shown={members.length} noun="members" />
        </Card>
      )}
      {dialog}
    </>
  );
}

function CompanyTickets({ id }: { id: string }) {
  const q = useCompanyTickets(id);
  const tickets = q.data?.pages.flatMap((p) => p.tickets) ?? [];
  if (q.isPending) return <Skeleton className="h-40" />;
  if (q.isError) return <LoadError error={q.error} />;
  if (tickets.length === 0) {
    return (
      <Card>
        <EmptyState icon={<Inbox className="size-6" />} title="No tickets">
          Tickets from this company’s customers that you may see will show here.
        </EmptyState>
      </Card>
    );
  }
  return (
    <Card className="overflow-hidden rounded-2xl">
      <ul className="divide-y divide-border">
        {tickets.map((t) => (
          <li key={t.id}>
            <Link
              href={`/tickets/${t.id}`}
              className="group flex flex-wrap items-center gap-x-3 gap-y-1.5 px-4 py-3.5 transition-colors hover:bg-primary-soft/40 sm:px-5"
            >
              <span className="rounded-md bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                {t.label}
              </span>
              <span className="min-w-0 flex-1 basis-48 truncate font-medium">{t.subject}</span>
              <span className="truncate text-xs text-muted-foreground">{t.contact?.name}</span>
              <PriorityBadge priority={t.priority} />
              <StatusBadge status={t.status} />
              <span className="inline-flex items-center gap-1 text-xs text-subtle-foreground">
                <Clock className="size-3" aria-hidden /> {timeAgo(t.updated_at)}
              </span>
            </Link>
          </li>
        ))}
      </ul>
      <InfiniteScroll query={q} shown={tickets.length} noun="tickets" />
    </Card>
  );
}
