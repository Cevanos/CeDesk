"use client";

import { CheckCircle2, RotateCw } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { Badge, Button, Card, Select, Skeleton } from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import {
  useFailedEmails,
  useFailedEvents,
  useProviderCatalog,
  useProviders,
  useRetryEmail,
  useRetryEvent,
  useRetryFailedEmails,
} from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import { errorLabel } from "@/lib/email-provider";
import { formatDateTime } from "@/lib/utils";

function None({ what }: { what: string }) {
  return (
    <Card className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
      <CheckCircle2 className="size-4 text-success" aria-hidden /> No failed {what}.
    </Card>
  );
}

/** Admin: anything that failed to leave the system, with a "Send again" button. */
export function FailedView() {
  return (
    <div className="space-y-8">
      <FailedEmails />
      <FailedEvents />
    </div>
  );
}

function FailedEmails() {
  const q = useFailedEmails();
  const retry = useRetryEmail();
  const catalog = useProviderCatalog();
  const providersOn = catalog.available === true;
  const providers = useProviders(providersOn);
  const retryAll = useRetryFailedEmails();
  const [provider, setProvider] = useState("");
  const [reroute, setReroute] = useState(false);
  const [more, setMore] = useState(false);
  const nameOf = (id?: string | null) =>
    providers.data?.find((p) => p.id === id)?.name ?? "Provider";
  const rows = (q.data ?? []).filter((m) => !provider || m.provider_id === provider);

  const sendAll = () =>
    retryAll.mutate(
      { provider_id: provider, reroute },
      {
        onSuccess: (r) => {
          setMore(r.more);
          toast.success(
            `${r.count} ${r.count === 1 ? "email" : "emails"} queued again` +
              (r.rerouted ? ` (${r.rerouted} through another provider)` : ""),
          );
        },
        onError: (e) => toast.error(e instanceof ApiError ? e.userMessage : "Couldn't queue them"),
      },
    );

  return (
    <section aria-labelledby="failed-emails">
      <h2 id="failed-emails" className="text-base font-semibold">
        Failed emails
      </h2>
      <p className="mt-1 mb-3 text-sm text-muted-foreground">
        Replies that could not be delivered after several tries.
      </p>
      {q.isPending ? (
        <Skeleton className="h-20" />
      ) : q.isError ? (
        <LoadError error={q.error} />
      ) : q.data.length === 0 ? (
        <None what="emails" />
      ) : (
        <>
          {providersOn && (
            <div className="mb-3 flex flex-wrap items-end gap-3">
              <div className="w-56">
                <label
                  htmlFor="failed-provider"
                  className="mb-1 block text-[13px] font-medium text-foreground-2"
                >
                  Provider
                </label>
                <Select
                  id="failed-provider"
                  value={provider}
                  onChange={(e) => {
                    setProvider(e.target.value);
                    setMore(false);
                  }}
                  options={[
                    { value: "", label: "All providers" },
                    ...(providers.data ?? []).map((p) => ({ value: p.id, label: p.name })),
                  ]}
                />
              </div>
              {provider && (
                <>
                  <label className="flex items-center gap-2 pb-2 text-sm">
                    <input
                      type="checkbox"
                      className="size-4 accent-[var(--primary)]"
                      checked={reroute}
                      onChange={(e) => setReroute(e.target.checked)}
                    />
                    Through the provider each address uses now
                  </label>
                  <Button variant="outline" loading={retryAll.isPending} onClick={sendAll}>
                    <RotateCw className="size-3.5" aria-hidden /> Send all again
                  </Button>
                </>
              )}
              {more && (
                <p
                  role="status"
                  className="flex items-center gap-2 pb-2 text-sm text-muted-foreground"
                >
                  More are left.
                  <Button
                    size="sm"
                    variant="outline"
                    loading={retryAll.isPending}
                    onClick={sendAll}
                  >
                    Send the next ones
                  </Button>
                </p>
              )}
            </div>
          )}
          {rows.length === 0 && <None what="emails for this provider" />}
          {rows.length > 0 && (
            <Card className="overflow-hidden">
              <ul className="divide-y divide-border">
                {rows.map((m) => (
                  <li key={m.id} className="flex flex-wrap items-start gap-3 px-4 py-3">
                    <div className="min-w-0 flex-1 basis-64">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{m.subject || "(no subject)"}</span>
                        {m.via === "provider" && <Badge tone="info">{nameOf(m.provider_id)}</Badge>}
                        {m.via === "microsoft" && <Badge>Microsoft 365</Badge>}
                        {m.ticket_label && m.ticket_id && (
                          <Link
                            href={`/tickets/${m.ticket_id}`}
                            className="font-mono text-xs text-primary-ink hover:underline"
                          >
                            {m.ticket_label}
                          </Link>
                        )}
                      </div>
                      <div className="text-xs text-muted-foreground">
                        To {m.to.join(", ")} · {m.attempts} {m.attempts === 1 ? "try" : "tries"} ·{" "}
                        {formatDateTime(m.created_at)}
                      </div>
                      {m.last_error && (
                        <p className="mt-1 text-xs text-danger">
                          {m.last_error}
                          {m.error_code && (
                            <Badge tone="danger" className="ml-2 align-middle">
                              {errorLabel(m.error_code)}
                            </Badge>
                          )}
                        </p>
                      )}
                    </div>
                    {m.can_retry ? (
                      <Button
                        size="sm"
                        variant="outline"
                        loading={retry.isPending && retry.variables === m.id}
                        disabled={retry.isPending}
                        onClick={() =>
                          retry.mutate(m.id, {
                            onSuccess: () => toast.success("Queued to send again"),
                          })
                        }
                      >
                        <RotateCw className="size-3.5" /> Send again
                      </Button>
                    ) : (
                      <Badge>Can&apos;t retry</Badge>
                    )}
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </>
      )}
    </section>
  );
}

function FailedEvents() {
  const q = useFailedEvents();
  const retry = useRetryEvent();
  return (
    <section aria-labelledby="failed-events">
      <h2 id="failed-events" className="text-base font-semibold">
        Failed events
      </h2>
      <p className="mt-1 mb-3 text-sm text-muted-foreground">
        Messages to other systems that did not go through, for example a reply to a Cevanos chat
        while Cevanos could not be reached.
      </p>
      {q.isPending ? (
        <Skeleton className="h-20" />
      ) : q.isError ? (
        <LoadError error={q.error} />
      ) : q.data.length === 0 ? (
        <None what="events" />
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-border">
            {q.data.map((ev) => (
              <li key={ev.id} className="flex flex-wrap items-start gap-3 px-4 py-3">
                <div className="min-w-0 flex-1 basis-64">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{ev.event}</span>
                    {ev.ticket_id && (
                      <Link
                        href={`/tickets/${ev.ticket_id}`}
                        className="text-xs text-primary-ink hover:underline"
                      >
                        Open ticket
                      </Link>
                    )}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    Failed {formatDateTime(ev.failed_at)} · {ev.attempts}{" "}
                    {ev.attempts === 1 ? "try" : "tries"}
                  </div>
                  {ev.last_error && <p className="mt-1 text-xs text-danger">{ev.last_error}</p>}
                </div>
                <Button
                  size="sm"
                  variant="outline"
                  loading={retry.isPending && retry.variables === ev.id}
                  disabled={retry.isPending}
                  onClick={() =>
                    retry.mutate(ev.id, { onSuccess: () => toast.success("Queued to send again") })
                  }
                >
                  <RotateCw className="size-3.5" /> Send again
                </Button>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </section>
  );
}
