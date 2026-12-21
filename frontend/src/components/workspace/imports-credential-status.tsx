"use client";

import { KeyRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { useConfirm } from "@/components/ui/confirm";
import { Button, Skeleton } from "@/components/ui/primitives";
import { ReconnectButton } from "@/components/workspace/imports-oauth";
import { conflictMessage } from "@/components/workspace/imports-run-extras";
import { label } from "@/components/workspace/imports-sources";
import {
  useCloseImportConnection,
  useExtendSync,
  useImportConnection,
} from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type { ConnectionInfo } from "@/lib/api/import-types";
import { OAUTH_SOURCES, needsReconnect } from "@/lib/import-oauth";
import { formatDateTime } from "@/lib/utils";

export const MAX_SYNC_EXTENSIONS = 12;

/** The plain-language lines for a connection's stored key and uploaded files. */
export function credentialLines(
  c: ConnectionInfo,
  ctx: { syncOn: boolean; running: boolean; failed: boolean },
  now: Date = new Date(),
): { text: string; warn?: boolean }[] {
  const out: { text: string; warn?: boolean }[] = [];
  if (c.credentials_stored === false) out.push({ text: "Credentials deleted." });
  else if (c.credentials_stored && c.credentials_until) {
    const until = formatDateTime(c.credentials_until);
    if (ctx.syncOn) {
      const warn = !!c.sync_warn_at && now >= new Date(c.sync_warn_at);
      out.push({ text: `Your key stays stored while syncing, until ${until}.`, warn });
    } else out.push({ text: `Credentials stored (encrypted). Deleted on ${until}.` });
  }
  if (c.files_until)
    out.push({ text: `Uploaded files deleted on ${formatDateTime(c.files_until)}.` });
  if (!c.credentials_until && !c.files_until && ctx.running)
    out.push({ text: "Kept while the import runs." });
  if (ctx.failed && c.credentials_until && c.credentials_stored !== false)
    out.push({
      text: `You can resume until ${formatDateTime(c.credentials_until)}; after that, connect again.`,
    });
  return out;
}

export function ImportCredentialStatus({
  connectionId,
  syncOn = false,
  running = false,
  failed = false,
  runError = null,
}: {
  connectionId: string;
  syncOn?: boolean;
  running?: boolean;
  failed?: boolean;
  /** The run's or check's error: "Connect again" in it offers Reconnect for sign-in sources. */
  runError?: string | null;
}) {
  const q = useImportConnection(connectionId);
  const extend = useExtendSync(connectionId);
  const close = useCloseImportConnection(connectionId);
  const { ask, dialog } = useConfirm();
  const [error, setError] = useState<string | null>(null);
  const [closed, setClosed] = useState(false);

  if (q.isPending) return <Skeleton className="h-10" />;
  if (q.isError) return null;
  const c = q.data;
  const lines = credentialLines(c, { syncOn, running, failed });
  const warn = syncOn && lines.some((l) => l.warn);
  const stored = c.credentials_stored !== false && !closed;
  const reconnect =
    needsReconnect(runError) && (OAUTH_SOURCES as readonly string[]).includes(c.source);
  if (lines.length === 0 && !stored && !reconnect) return null;

  return (
    <section
      aria-label="Credentials and files"
      className="space-y-2 rounded-xl bg-surface-2 p-3 text-sm"
    >
      {dialog}
      <div className="flex items-start gap-2">
        <KeyRound className="mt-0.5 size-4 flex-none text-muted-foreground" aria-hidden />
        <ul className="flex-1 space-y-0.5">
          {(closed ? [{ text: "Credentials deleted." }] : lines).map((l) => (
            <li key={l.text} className={l.warn ? "font-medium text-warning" : undefined}>
              {l.text}
            </li>
          ))}
        </ul>
      </div>
      {error && (
        <p role="alert" className="text-xs text-danger">
          {error}
        </p>
      )}
      {reconnect && (
        <ReconnectButton source={c.source} label={label(c.source)} connectionId={connectionId} />
      )}
      <div className="flex flex-wrap gap-2">
        {warn && c.sync_extensions < MAX_SYNC_EXTENSIONS && (
          <Button
            size="sm"
            loading={extend.isPending}
            onClick={() => {
              setError(null);
              extend.mutate(undefined, {
                onSuccess: () => toast.success("Syncing extended by 30 days"),
                onError: (e) =>
                  setError(e instanceof ApiError ? conflictMessage(e) : "Couldn't extend."),
              });
            }}
          >
            Keep syncing 30 more days
          </Button>
        )}
        {stored && (
          <Button
            size="sm"
            variant="outline"
            loading={close.isPending}
            onClick={() =>
              ask({
                title: "Disconnect and delete credentials?",
                message: "The stored key is deleted. To import again you will connect again.",
                confirmLabel: "Disconnect",
                tone: "warning",
                run: () =>
                  close.mutateAsync().then(
                    () => {
                      setClosed(true);
                      void q.refetch();
                      toast.success("Credentials deleted");
                    },
                    (e) => setError(e instanceof ApiError ? conflictMessage(e) : "Couldn't close."),
                  ),
              })
            }
          >
            Disconnect and delete credentials
          </Button>
        )}
      </div>
    </section>
  );
}
