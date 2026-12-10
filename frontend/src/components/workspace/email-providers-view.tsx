"use client";

import { Loader2, Mail, Pencil, Plus, Power, Star, Trash2, Zap } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { useConfirm } from "@/components/ui/confirm";
import { Badge, Button, Card, EmptyState, Skeleton } from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import { Capabilities, TestOutcome } from "@/components/workspace/provider-capabilities";
import { ProviderDialog } from "@/components/workspace/provider-dialog";
import {
  useDeleteProvider,
  useProviderCatalog,
  useProviders,
  useSaveProvider,
  useTestProvider,
} from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type { ProviderBody, ProviderOut, ProviderTestResult } from "@/lib/api/email-provider-types";
import { errorLabel, kindLabel, STATUS_PILL } from "@/lib/email-provider";
import { timeAgo } from "@/lib/utils";

const MAX_PROVIDERS = 10;

export function StatusPill({ status }: { status: string }) {
  const s = STATUS_PILL[status] ?? STATUS_PILL.unverified!;
  return <Badge tone={s.tone}>{s.text}</Badge>;
}

const errText = (e: unknown, fallback: string) =>
  e instanceof ApiError ? e.userMessage : fallback;

/** Settings › Email › Providers. */
export function EmailProvidersView({ focusId }: { focusId?: string | null }) {
  const catalog = useProviderCatalog();
  const list = useProviders();
  const save = useSaveProvider();
  const del = useDeleteProvider();
  const test = useTestProvider();
  const { ask, dialog } = useConfirm();
  const [editing, setEditing] = useState<ProviderOut | "new" | null>(null);
  const [results, setResults] = useState<Record<string, ProviderTestResult>>({});
  const [testingId, setTestingId] = useState<string | null>(null);

  // A health banner link opens that provider, until it is closed.
  const [dismissed, setDismissed] = useState<string | null>(null);
  const focused =
    focusId && dismissed !== focusId ? (list.data?.find((x) => x.id === focusId) ?? null) : null;
  const target = editing ?? focused;

  const cat = catalog.data ?? [];
  const providers = list.data ?? [];

  /** Remove default / turn off the default while addresses use it: the API answers 409. */
  const patch = (p: ProviderOut, body: ProviderBody, done: string) =>
    save.mutate(
      { id: p.id, ...body },
      {
        onSuccess: () => toast.success(done),
        onError: (e) => {
          if (e instanceof ApiError && e.status === 409 && (p.address_count ?? 0) > 0) {
            ask({
              title: "Move addresses to CeDesk's mail service?",
              message: `${p.address_count} ${p.address_count === 1 ? "address" : "addresses"} will go back to CeDesk's own mail service.`,
              detail: p.name,
              confirmLabel: "Move and continue",
              tone: "warning",
              run: () =>
                save
                  .mutateAsync({ id: p.id, ...body, move_to_server: true })
                  .then(() => toast.success(done))
                  .catch((err) => toast.error(errText(err, "Couldn't save"))),
            });
          } else toast.error(errText(e, "Couldn't save"));
        },
      },
    );

  const remove = (p: ProviderOut) => {
    const run = (moveToServer: boolean) =>
      del
        .mutateAsync({ id: p.id, moveToServer })
        .then(() => toast.success("Provider deleted"))
        .catch((e) => toast.error(errText(e, "Couldn't delete")));
    const needsMove = p.is_default && (p.address_count ?? 0) > 0;
    ask({
      title: "Delete this provider?",
      message: needsMove
        ? `${p.address_count} ${p.address_count === 1 ? "address" : "addresses"} will go back to CeDesk's own mail service.`
        : "Emails will no longer be sent through it.",
      detail: p.name,
      confirmLabel: "Delete",
      run: () => run(needsMove),
    });
  };

  const runTest = (p: ProviderOut) => {
    setTestingId(p.id);
    test.mutate(p.id, {
      onSuccess: (r) => setResults((x) => ({ ...x, [p.id]: r })),
      onError: (e) => {
        // 409 = tested less than 10 seconds ago: the sentence is the answer.
        toast.error(errText(e, "The test failed"));
      },
      onSettled: () => setTestingId(null),
    });
  };

  return (
    <div className="space-y-4">
      {dialog}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted-foreground">
          Send, and optionally receive, your support email through your own mail provider. An email
          for a provider only goes through that provider: when it can&apos;t, the email fails where
          you can see it. It never goes another way.
        </p>
        {providers.length < MAX_PROVIDERS && (
          <Button onClick={() => setEditing("new")} disabled={!catalog.isSuccess}>
            <Plus className="size-4" aria-hidden /> Add provider
          </Button>
        )}
      </div>

      {list.isPending ? (
        <Skeleton className="h-32" />
      ) : list.isError ? (
        <LoadError error={list.error} />
      ) : providers.length === 0 ? (
        <Card>
          <EmptyState icon={<Mail className="size-6" />} title="No providers yet">
            Your emails go out through CeDesk&apos;s own mail service. Add a provider to send from
            your own Amazon SES, Zoho, SendGrid, Mailgun, Postmark or SMTP server.
          </EmptyState>
        </Card>
      ) : (
        <ul className="space-y-3">
          {providers.map((p) => (
            <ProviderCard
              key={p.id}
              p={p}
              label={kindLabel(p.kind, cat)}
              testing={testingId === p.id}
              result={results[p.id]}
              busy={save.isPending || del.isPending}
              onTest={() => runTest(p)}
              onEdit={() => setEditing(p)}
              onDefault={() =>
                patch(
                  p,
                  { is_default: !p.is_default },
                  p.is_default ? "Default removed" : `${p.name} is now the default`,
                )
              }
              onEnabled={() =>
                patch(
                  p,
                  { enabled: !p.enabled },
                  p.enabled ? `${p.name} turned off` : `${p.name} turned on`,
                )
              }
              onDelete={() => remove(p)}
            />
          ))}
        </ul>
      )}

      <ProviderDialog
        open={target !== null}
        existing={target === "new" ? null : target}
        catalog={cat}
        onClose={() => {
          setEditing(null);
          setDismissed(focusId ?? null);
        }}
      />
    </div>
  );
}

function ProviderCard({
  p,
  label,
  testing,
  result,
  busy,
  onTest,
  onEdit,
  onDefault,
  onEnabled,
  onDelete,
}: {
  p: ProviderOut;
  label: string;
  testing: boolean;
  result?: ProviderTestResult;
  busy: boolean;
  onTest: () => void;
  onEdit: () => void;
  onDefault: () => void;
  onEnabled: () => void;
  onDelete: () => void;
}) {
  const n = p.address_count ?? 0;
  const shown = result?.provider ?? p;
  return (
    <li>
      <Card className="p-4">
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1 basis-64">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="font-medium">{p.name}</h3>
              <span className="text-xs text-muted-foreground">{label}</span>
              {p.is_default && <Badge tone="primary">Default</Badge>}
              {!p.enabled && <Badge>Off</Badge>}
              <StatusPill status={p.status} />
            </div>
            <p className="mt-1 text-xs text-muted-foreground">
              Used by {n} {n === 1 ? "address" : "addresses"}
              {p.last_sent_at ? ` · Last sent ${timeAgo(p.last_sent_at)}` : ""}
              {p.last_received_at ? ` · Last received ${timeAgo(p.last_received_at)}` : ""}
            </p>
            {p.status === "error" && p.status_message && (
              <p
                role="alert"
                className="mt-2 rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger"
              >
                {p.status_message}
                {p.status_code && (
                  <span className="mt-0.5 block text-[11px] opacity-80">
                    {errorLabel(p.status_code)}
                    {p.status_code === "cannot_open_secret" && (
                      <>
                        {" · "}
                        <button type="button" className="underline" onClick={onEdit}>
                          Enter the password/key again
                        </button>
                      </>
                    )}
                  </span>
                )}
              </p>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Button size="sm" variant="outline" onClick={onTest} disabled={testing}>
              {testing ? (
                <Loader2 className="size-3.5 animate-spin" aria-hidden />
              ) : (
                <Zap className="size-3.5" aria-hidden />
              )}
              Test
            </Button>
            <Button size="sm" variant="outline" onClick={onEdit}>
              <Pencil className="size-3.5" aria-hidden /> Edit
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={onDefault}>
              <Star className="size-3.5" aria-hidden />{" "}
              {p.is_default ? "Remove default" : "Make default"}
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={onEnabled}>
              <Power className="size-3.5" aria-hidden /> {p.enabled ? "Turn off" : "Turn on"}
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={onDelete}>
              <Trash2 className="size-3.5" aria-hidden /> Delete
            </Button>
          </div>
        </div>
        {!p.enabled && (
          <p className="mt-2 text-xs text-muted-foreground">
            Off: its emails wait and then fail; none is sent another way. Email in and delivery
            events still arrive.
          </p>
        )}
        {testing && (
          <p role="status" className="mt-3 flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden /> Testing… up to 30 seconds.
          </p>
        )}
        {result && !testing && (
          <div className="mt-3">
            <TestOutcome result={result} />
          </div>
        )}
        {(result || p.capabilities) && !testing && (
          <div className="mt-3">
            <Capabilities provider={shown} />
          </div>
        )}
      </Card>
    </li>
  );
}
