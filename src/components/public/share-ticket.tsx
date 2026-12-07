"use client";

import { Share2, UserMinus, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { publicErrorMessage, publicFieldError } from "@/components/public/errors";
import { Button, Card, Field, Input, Select, Skeleton } from "@/components/ui/primitives";
import {
  usePortalShares,
  useRemovePortalShare,
  useSharePortalTicket,
  useWorkspaceSlug,
} from "@/hooks/use-portal";
import type { ShareRole } from "@/lib/api/types";
import { bind, bindSelect, fieldError, useFormik, yup } from "@/lib/forms";

export const ROLE_LABEL: Record<ShareRole, string> = {
  view: "View",
  reply: "View and reply",
};

const ROLE_OPTIONS = (Object.keys(ROLE_LABEL) as ShareRole[]).map((r) => ({
  value: r,
  label: ROLE_LABEL[r],
}));

/** The panel the person who opened a ticket uses to let colleagues read (or reply to) it. */
export function ShareTicket({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-4">
      <Button variant="outline" size="sm" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <Share2 className="size-4" /> Share
      </Button>
      {open && <SharePanel id={id} onClose={() => setOpen(false)} />}
    </div>
  );
}

function SharePanel({ id, onClose }: { id: string; onClose: () => void }) {
  const shares = usePortalShares(id);
  const share = useSharePortalTicket(id);
  // Its own mutation, so changing a role doesn't spin the Invite button.
  const changeRole = useSharePortalTicket(id);
  const remove = useRemovePortalShare(id);
  const [error, setError] = useState<string | null>(null);
  const form = useFormik<{ email: string; role: ShareRole }>({
    initialValues: { email: "", role: "view" },
    validationSchema: yup.object({
      email: yup.string().trim().email("Enter a valid email address.").required("Enter an email."),
    }),
    onSubmit: (v, h) => {
      setError(null);
      share.mutate(
        { email: v.email.trim(), role: v.role },
        {
          onSuccess: () => h.resetForm(),
          onError: (e) => {
            const m = publicFieldError(e, "email");
            if (m) h.setFieldError("email", m);
            else setError(publicErrorMessage(e));
          },
        },
      );
    },
  });

  return (
    <Card className="mt-3 rounded-2xl p-4 sm:p-5">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold">Share this ticket</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            Anyone you add can read this ticket after signing in with a code sent to their email.
          </p>
        </div>
        <Button variant="ghost" size="sm" aria-label="Close" onClick={onClose}>
          <X className="size-4" />
        </Button>
      </div>

      <form noValidate className="mt-4 grid gap-3 sm:grid-cols-[1fr_11rem_auto] sm:items-end" onSubmit={form.handleSubmit}>
        <Field label="Email" htmlFor="sh-email" error={fieldError(form, "email")}>
          <Input id="sh-email" type="email" autoComplete="off" {...bind(form, "email")} />
        </Field>
        <Field label="Access" htmlFor="sh-role">
          <Select
            id="sh-role"
            {...bindSelect(form, "role")}
            options={ROLE_OPTIONS}
          />
        </Field>
        <Button type="submit" loading={share.isPending}>
          Invite
        </Button>
      </form>
      {error && (
        <p role="alert" className="mt-3 text-sm text-danger">
          {error}
        </p>
      )}
      <p className="mt-3 text-xs text-muted-foreground">
        They get one email a day about this ticket. Removing access later can&apos;t recall an email
        already sent.
      </p>

      <h3 className="mt-5 text-sm font-semibold">People with access</h3>
      {shares.isPending ? (
        <Skeleton className="mt-2 h-10" />
      ) : shares.isError ? (
        <p role="alert" className="mt-2 text-sm text-danger">
          {publicErrorMessage(shares.error)}
        </p>
      ) : shares.data.length === 0 ? (
        <p className="mt-2 text-sm text-muted-foreground">Only you.</p>
      ) : (
        <ul className="mt-2 divide-y divide-border rounded-lg border border-border">
          {shares.data.map((s) => (
            <li key={s.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2">
              <span className="min-w-0 flex-1 truncate text-sm font-medium">{s.email}</span>
              <Select
                aria-label={`Access for ${s.email}`}
                className="w-44"
                searchable={false}
                value={s.role}
                options={ROLE_OPTIONS}
                disabled={changeRole.isPending}
                onChange={(e) => {
                  const role = e.target.value as ShareRole;
                  if (role === s.role) return;
                  setError(null);
                  changeRole.mutate(
                    { email: s.email, role },
                    { onError: (err) => setError(publicErrorMessage(err)) },
                  );
                }}
              />
              <Button
                size="sm"
                variant="ghost"
                aria-label={`Remove ${s.email}`}
                disabled={remove.isPending}
                onClick={() =>
                  remove.mutate(s.id, { onError: (e) => setError(publicErrorMessage(e)) })
                }
              >
                <UserMinus className="size-3.5" /> Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

/** For a colleague: a note, and a way to stop following (removes only their own row). */
export function SharedWithYou({ id, by, canReply }: { id: string; by?: string | null; canReply: boolean }) {
  const shares = usePortalShares(id);
  const remove = useRemovePortalShare(id);
  const ws = useWorkspaceSlug();
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const mine = shares.data?.[0];
  return (
    <div className="mt-4 rounded-xl border border-border bg-surface-2/60 px-4 py-3 text-sm">
      <p>
        {by ? `Shared by ${by}. ` : "Shared with you. "}
        {!canReply && <span className="font-medium">You can view this ticket.</span>}
      </p>
      {mine && (
        <Button
          className="mt-2"
          size="sm"
          variant="outline"
          loading={remove.isPending}
          onClick={() => {
            setError(null);
            remove.mutate(mine.id, {
              onSuccess: () => router.replace(`/${encodeURIComponent(ws)}/portal`),
              onError: (e) => setError(publicErrorMessage(e)),
            });
          }}
        >
          Stop following
        </Button>
      )}
      {error && (
        <p role="alert" className="mt-2 text-sm text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
