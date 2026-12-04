"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Cloud, TriangleAlert } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef } from "react";
import { toast } from "sonner";

import { useConfirm } from "@/components/ui/confirm";
import { Badge, Button } from "@/components/ui/primitives";
import {
  useConnectMicrosoft,
  useDisconnectMicrosoft,
  useMicrosoftAvailability,
} from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type { EmailAddress } from "@/lib/api/types";
import { timeAgo } from "@/lib/utils";

/** What the `?microsoft=` result means, to show after Microsoft sends the admin back. */
export const MICROSOFT_RESULTS: Record<string, { ok: boolean; text: string }> = {
  connected: { ok: true, text: "Connected to Microsoft 365." },
  denied: { ok: false, text: "Microsoft 365 access was not approved." },
  expired: { ok: false, text: "That link expired. Start again." },
  wrong_tenant: {
    ok: false,
    text: "Sign in with the Microsoft 365 account of the company that owns this address.",
  },
  tenant_taken: {
    ok: false,
    text: "This Microsoft company is already connected to another workspace.",
  },
  no_access: { ok: false, text: "That account cannot open this mailbox." },
  campaigns: { ok: false, text: "Remove this address from its campaigns first." },
  try_again: { ok: false, text: "Microsoft could not be reached. Try again." },
  unavailable: { ok: false, text: "Microsoft 365 is not available on this server." },
};

/** Shows the result Microsoft sent back in the URL once, then clears it. */
export function useMicrosoftReturn() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const qc = useQueryClient();
  const handled = useRef(false);
  const result = params.get("microsoft");

  useEffect(() => {
    if (!result || handled.current) return;
    handled.current = true;
    const known = MICROSOFT_RESULTS[result];
    if (known?.ok) toast.success(known.text);
    else toast.error(known?.text ?? "Microsoft 365 could not be connected.");
    void qc.invalidateQueries({ queryKey: queryKeys.emailAddresses.all });
    const next = new URLSearchParams(params.toString());
    next.delete("microsoft");
    next.delete("address");
    const q = next.toString();
    router.replace(q ? `${pathname}?${q}` : pathname);
  }, [result, params, router, pathname, qc]);
}

const STATUS: Record<string, { tone: "success" | "warning" | "danger"; label: string }> = {
  connected: { tone: "success", label: "Connected" },
  needs_reconnect: { tone: "warning", label: "Needs reconnecting" },
  error: { tone: "danger", label: "Error" },
};

/** Connect / status / disconnect for one address's Microsoft 365 mailbox (Admin only). */
export function MicrosoftSection({ address: a }: { address: EmailAddress }) {
  const avail = useMicrosoftAvailability();
  const connect = useConnectMicrosoft();
  const disconnect = useDisconnectMicrosoft();
  const { ask, dialog } = useConfirm();
  const ms = a.microsoft;

  const onError = (err: unknown) =>
    toast.error(err instanceof ApiError ? err.userMessage : "Couldn't reach Microsoft 365");
  const start = () => connect.mutate(a.id, { onError });

  if (!ms) {
    // Nothing to show until we know; hide it when the server has no Microsoft app.
    if (avail.isPending || avail.isError) return null;
    if (!avail.data?.available)
      return (
        <p className="basis-full text-[13px] text-muted-foreground">
          Microsoft 365 isn&apos;t available.
          {avail.data?.reason ? ` ${avail.data.reason}` : ""}
        </p>
      );
    return (
      <div className="basis-full text-[13px]">
        <Button size="sm" variant="outline" loading={connect.isPending} onClick={start}>
          <Cloud className="size-3.5" /> Connect Microsoft 365
        </Button>
        <p className="mt-1 text-xs text-muted-foreground">
          Read mail and send replies from this address&apos;s Microsoft 365 mailbox. No forwarding
          needed.
        </p>
      </div>
    );
  }

  const st = STATUS[ms.status] ?? { tone: "warning" as const, label: ms.status };
  const attention = ms.status !== "connected";
  return (
    <section aria-label="Microsoft 365" className="basis-full text-[13px]">
      {dialog}
      <div className="flex flex-wrap items-center gap-2">
        <Cloud className="size-4 text-primary-ink" aria-hidden />
        <span className="font-medium">Microsoft 365</span>
        <Badge tone={st.tone}>{st.label}</Badge>
        <div className="ml-auto flex gap-2">
          {attention && (
            <Button size="sm" variant="outline" loading={connect.isPending} onClick={start}>
              Reconnect
            </Button>
          )}
          <Button
            size="sm"
            variant="ghost"
            disabled={disconnect.isPending}
            onClick={() =>
              ask({
                title: "Disconnect Microsoft 365?",
                message:
                  "CeDesk will stop reading and sending mail through this mailbox. Emails already queued may be affected.",
                detail: a.address,
                confirmLabel: "Disconnect",
                run: () =>
                  disconnect.mutate(a.id, {
                    onSuccess: () => toast.success("Microsoft 365 disconnected"),
                    onError,
                  }),
              })
            }
          >
            Disconnect
          </Button>
        </div>
      </div>
      {attention && ms.status_detail && (
        <p role="alert" className="mt-1.5 flex items-center gap-1.5 text-warning">
          <TriangleAlert className="size-3.5 shrink-0" aria-hidden /> {ms.status_detail}
        </p>
      )}
      <dl className="mt-1.5 grid gap-x-6 gap-y-0.5 text-xs text-muted-foreground sm:grid-cols-3">
        {ms.connected_since && (
          <div>
            <dt className="inline">Connected </dt>
            <dd className="inline">{timeAgo(ms.connected_since)}</dd>
          </div>
        )}
        <div>
          <dt className="inline">Last checked for mail </dt>
          <dd className="inline">{ms.last_polled_at ? timeAgo(ms.last_polled_at) : "never"}</dd>
        </div>
        <div>
          <dt className="inline">Last ticket created </dt>
          <dd className="inline">
            {ms.last_received_at ? timeAgo(ms.last_received_at) : "none yet"}
          </dd>
        </div>
      </dl>
      <p className="mt-1 text-xs text-muted-foreground">
        Only mail that arrives after the address was connected is read; older mail isn&apos;t
        imported. Replies can take a little while to send.
      </p>
    </section>
  );
}
