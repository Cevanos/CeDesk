"use client";

import { ArrowLeft, Plus, Send, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { INCIDENT_TONE } from "@/components/incidents/incidents-view";
import { useConfirm } from "@/components/ui/confirm";
import { Dialog } from "@/components/ui/overlay";
import { PageContainer } from "@/components/ui/page-header";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  Input,
  Select,
  Skeleton,
  Textarea,
} from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import { useCurrentUser } from "@/hooks/use-auth";
import { useAgents, useTeams } from "@/hooks/use-workspace";
import {
  useAddIncidentTickets,
  useIncident,
  useIncidentUpdate,
  usePatchIncident,
  useRemoveIncidentTicket,
  useResolveIncident,
} from "@/hooks/workspace/incidents";
import { ApiError } from "@/lib/api/client";
import type {
  IncidentDetail,
  IncidentUpdatePreview,
  IncidentUpdateResult,
} from "@/lib/api/differentiator-types";
import { formatDateTime } from "@/lib/utils";

const msg = (e: unknown, fallback = "Something went wrong.") =>
  e instanceof ApiError ? e.userMessage : fallback;

export function IncidentPage({ id }: { id: string }) {
  const { perms } = useCurrentUser();
  const q = useIncident(id);
  if (!perms.assignOthers) {
    return (
      <PageContainer>
        <EmptyState title="Incidents are for Supervisors and Admins" />
      </PageContainer>
    );
  }
  if (q.isPending) {
    return (
      <PageContainer>
        <Skeleton className="h-64" />
      </PageContainer>
    );
  }
  if (q.isError) {
    return (
      <PageContainer>
        {q.error instanceof ApiError && q.error.status === 404 ? (
          <EmptyState title="Incident not found">
            It may belong to teams you don&apos;t manage.
          </EmptyState>
        ) : (
          <LoadError error={q.error} />
        )}
      </PageContainer>
    );
  }
  return (
    <PageContainer>
      <Body inc={q.data} />
    </PageContainer>
  );
}

function Body({ inc }: { inc: IncidentDetail }) {
  const patch = usePatchIncident(inc.id);
  const teams = useTeams();
  const agents = useAgents();
  const [resolving, setResolving] = useState(false);
  const [title, setTitle] = useState(inc.title);
  const isOpen = inc.state === "open";

  const save = (body: Parameters<typeof patch.mutate>[0], ok?: string) =>
    patch.mutate(body, {
      onSuccess: () => ok && toast.success(ok),
      onError: (e) => toast.error(msg(e)),
    });

  return (
    <div className="space-y-6">
      <Link
        href="/incidents"
        className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-3.5" /> Incidents
      </Link>

      <Card className="p-4 sm:p-6">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-md bg-surface-2 px-2 py-0.5 font-mono text-xs font-semibold text-muted-foreground">
            {inc.label}
          </span>
          <Badge tone={INCIDENT_TONE[inc.state]}>{inc.state}</Badge>
          <span className="text-xs text-muted-foreground">
            {inc.created_by_name ? `By ${inc.created_by_name}` : "Found by CeDesk"}
            {inc.created_at && ` · ${formatDateTime(inc.created_at)}`}
          </span>
        </div>

        {isOpen ? (
          <div className="mt-3 flex gap-2">
            <Input
              aria-label="Incident title"
              value={title}
              maxLength={200}
              onChange={(e) => setTitle(e.target.value)}
              onBlur={() =>
                title.trim() &&
                title.trim() !== inc.title &&
                save({ title: title.trim() }, "Title saved")
              }
            />
          </div>
        ) : (
          <h1 className="mt-3 text-xl font-semibold wrap-break-word">{inc.title}</h1>
        )}

        <p className="mt-2 text-sm text-muted-foreground">
          {inc.open_ticket_count ?? inc.ticket_count} open of {inc.ticket_count} tickets
          {inc.updates_sent ? ` · update sent to ${inc.updates_sent} customers` : ""}
        </p>

        {isOpen && (
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            <Field label="Owner" htmlFor="inc-owner">
              <Select
                id="inc-owner"
                disabled={patch.isPending}
                value={inc.owner?.id ?? ""}
                onChange={(e) => save({ owner_id: e.target.value || null })}
                options={[
                  { value: "", label: "Nobody" },
                  ...(agents.data ?? []).map((a) => ({ value: a.member_id, label: a.name })),
                ]}
              />
            </Field>
            <Field label="Team" htmlFor="inc-team">
              <Select
                id="inc-team"
                disabled={patch.isPending}
                value={inc.team?.id ?? ""}
                onChange={(e) => save({ team_id: e.target.value || null })}
                options={[
                  { value: "", label: "None" },
                  ...(teams.data ?? []).map((t) => ({ value: t.id, label: t.name })),
                ]}
              />
            </Field>
          </div>
        )}
        {!isOpen && (inc.owner || inc.team) && (
          <p className="mt-2 text-sm text-muted-foreground">
            {[inc.owner && `Owner ${inc.owner.name}`, inc.team?.name].filter(Boolean).join(" · ")}
          </p>
        )}

        <div className="mt-4 flex flex-wrap gap-2">
          {inc.state === "suggested" && (
            <>
              <Button
                loading={patch.isPending}
                onClick={() => save({ state: "open" }, "Incident opened")}
              >
                Take it on
              </Button>
              <Button variant="outline" onClick={() => save({ state: "dismissed" }, "Dismissed")}>
                Dismiss
              </Button>
            </>
          )}
          {isOpen && (
            <>
              <Button onClick={() => setResolving(true)}>Resolve</Button>
              <Button variant="outline" onClick={() => save({ state: "dismissed" }, "Dismissed")}>
                Dismiss
              </Button>
            </>
          )}
          {(inc.state === "dismissed" || inc.state === "resolved") && (
            <Button variant="outline" onClick={() => save({ state: "open" }, "Reopened")}>
              Reopen
            </Button>
          )}
        </div>
      </Card>

      {inc.customer_update && (
        <Card className="p-4">
          <h2 className="text-sm font-semibold">Last update to customers</h2>
          <p className="mt-1 text-sm whitespace-pre-wrap text-muted-foreground">
            {inc.customer_update}
          </p>
        </Card>
      )}

      {isOpen && <UpdateCustomers inc={inc} />}
      <Tickets inc={inc} editable={isOpen} />

      <Dialog open={resolving} onClose={() => setResolving(false)} title={`Resolve ${inc.label}`}>
        {resolving && <ResolveForm inc={inc} onClose={() => setResolving(false)} />}
      </Dialog>
    </div>
  );
}

function Tickets({ inc, editable }: { inc: IncidentDetail; editable: boolean }) {
  const add = useAddIncidentTickets(inc.id);
  const remove = useRemoveIncidentTicket(inc.id);
  const { ask, dialog } = useConfirm();
  const [adding, setAdding] = useState(false);
  const [ids, setIds] = useState("");

  return (
    <section aria-labelledby="inc-tickets">
      {dialog}
      <div className="mb-2 flex items-center justify-between gap-3">
        <h2 id="inc-tickets" className="text-base font-semibold">
          Tickets
        </h2>
        {editable && !adding && (
          <Button size="sm" variant="outline" onClick={() => setAdding(true)}>
            <Plus className="size-3.5" /> Add tickets
          </Button>
        )}
      </div>
      {adding && (
        <form
          className="mb-3 flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            const ticket_ids = ids.split(/[\s,]+/).filter(Boolean);
            if (!ticket_ids.length) return;
            add.mutate(ticket_ids, {
              onSuccess: () => {
                toast.success("Tickets added");
                setIds("");
                setAdding(false);
              },
              // 422: a ticket can only be in one open incident. Show the sentence.
              onError: (err) => toast.error(msg(err)),
            });
          }}
        >
          <Input
            aria-label="Ticket IDs to add"
            placeholder="Ticket IDs, separated by spaces or commas"
            className="min-w-0 flex-1"
            value={ids}
            onChange={(e) => setIds(e.target.value)}
          />
          <Button type="submit" loading={add.isPending}>
            Add
          </Button>
          <Button variant="ghost" onClick={() => setAdding(false)}>
            Cancel
          </Button>
        </form>
      )}
      {inc.tickets.length === 0 ? (
        <Card className="p-6 text-center text-sm text-muted-foreground">No tickets yet.</Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-border">
            {inc.tickets.map((t) => (
              <li key={t.id} className="flex flex-wrap items-center gap-x-3 px-4 py-2.5 text-sm">
                <Link
                  href={`/tickets/${encodeURIComponent(t.id)}`}
                  className="flex min-w-0 flex-1 basis-56 items-center gap-2 hover:underline"
                >
                  <span className="font-mono text-xs font-semibold text-muted-foreground">
                    {t.label ?? t.id.slice(0, 8)}
                  </span>
                  <span className="wrap-break-word">{t.subject ?? "Ticket"}</span>
                </Link>
                {t.customer_erased && <Badge>Erased customer</Badge>}
                <span className="text-xs text-muted-foreground">
                  {[t.status, t.channel, t.assignee_name].filter(Boolean).join(" · ")}
                </span>
                {editable && (
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={`Remove ${t.label ?? "ticket"} from the incident`}
                    disabled={remove.isPending}
                    onClick={() =>
                      ask({
                        title: "Remove this ticket?",
                        message: "It leaves the incident and won't get its updates.",
                        detail: t.label ?? undefined,
                        confirmLabel: "Remove",
                        run: () => remove.mutate(t.id, { onError: (e) => toast.error(msg(e)) }),
                      })
                    }
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}
      {editable && (
        <p className="mt-2 text-xs text-muted-foreground">
          New tickets about this topic or tag join by themselves while the incident is open.
        </p>
      )}
    </section>
  );
}

function UpdateCustomers({ inc }: { inc: IncidentDetail }) {
  const upd = useIncidentUpdate(inc.id);
  const [text, setText] = useState("");
  const [preview, setPreview] = useState<IncidentUpdatePreview | null>(null);
  const [result, setResult] = useState<IncidentUpdateResult | null>(null);
  const [error, setError] = useState<string>();

  const run = (confirm: boolean) => {
    setError(undefined);
    upd.mutate(
      { text: text.trim(), confirm },
      {
        onSuccess: (r) => {
          if (confirm) {
            setResult(r as IncidentUpdateResult);
            setPreview(null);
            setText("");
          } else setPreview(r as IncidentUpdatePreview);
        },
        // 429: the bulk budget is used up. The message says so; try again later.
        onError: (e) => setError(msg(e)),
      },
    );
  };

  return (
    <Card className="p-4 sm:p-6">
      <h2 className="text-base font-semibold">Update customers</h2>
      <p className="mt-1 text-sm text-muted-foreground">
        Sends one reply on every ticket in this incident. Customers who were erased are skipped.
      </p>
      <Textarea
        aria-label="Update for customers"
        className="mt-3"
        rows={4}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          setPreview(null);
        }}
      />
      {error && (
        <p role="alert" className="mt-2 text-sm text-danger">
          {error}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {preview ? (
          <>
            <span className="text-sm font-medium">This goes to {preview.customers} customers.</span>
            <Button loading={upd.isPending} onClick={() => run(true)}>
              <Send className="size-4" /> Send to {preview.customers}
            </Button>
            <Button variant="ghost" onClick={() => setPreview(null)}>
              Cancel
            </Button>
          </>
        ) : (
          <Button
            variant="outline"
            disabled={!text.trim()}
            loading={upd.isPending}
            onClick={() => run(false)}
          >
            Preview
          </Button>
        )}
      </div>
      {result && (
        <div
          role="status"
          className="mt-4 rounded-xl border border-border bg-surface-2 p-3 text-sm"
        >
          <p className="font-medium">
            Sent {result.sent} of {result.customers}
            {result.skipped ? ` · ${result.skipped} skipped` : ""}
            {result.failed.length ? ` · ${result.failed.length} failed` : ""}
          </p>
          {result.failed.length > 0 && (
            <ul className="mt-2 space-y-1 text-danger">
              {result.failed.map((f, i) => (
                <li key={i}>
                  {f.ticket_label ?? f.ticket_id ?? "Ticket"}: {f.message}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Card>
  );
}

function ResolveForm({ inc, onClose }: { inc: IncidentDetail; onClose: () => void }) {
  const resolve = useResolveIncident(inc.id);
  const [also, setAlso] = useState(true);
  const [last, setLast] = useState("");
  const [error, setError] = useState<string>();
  const open = inc.open_ticket_count ?? inc.ticket_count;

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        setError(undefined);
        resolve.mutate(
          { resolve_tickets: also, final_update: last.trim() || undefined },
          {
            onSuccess: (r) => {
              toast.success(
                `${inc.label} resolved${also ? ` · ${r.tickets_resolved} tickets resolved` : ""}`,
              );
              if (r.failed.length) toast.error(`${r.failed.length} tickets couldn't be resolved.`);
              onClose();
            },
            // 422: tickets need a resolution receipt; the sentence says how many.
            onError: (err) => setError(msg(err)),
          },
        );
      }}
    >
      <label className="flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          className="mt-0.5 size-4"
          checked={also}
          onChange={(e) => setAlso(e.target.checked)}
        />
        Also resolve its {open} open tickets
      </label>
      <Field label="Last update to customers (optional)" htmlFor="inc-last">
        <Textarea id="inc-last" rows={3} value={last} onChange={(e) => setLast(e.target.value)} />
      </Field>
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" loading={resolve.isPending}>
          Resolve incident
        </Button>
      </div>
    </form>
  );
}
