"use client";

import { KeyRound, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { useConfirm } from "@/components/ui/confirm";
import { Dialog } from "@/components/ui/overlay";
import {
  Button,
  Card,
  EmptyState,
  Field,
  Input,
  Select,
  Skeleton,
} from "@/components/ui/primitives";
import { SecretDialog } from "@/components/workspace/api-keys-secret-dialog";
import { FormError, fieldErrors, LoadError } from "@/components/workspace/list-shared";
import { useMe } from "@/hooks/use-auth";
import {
  useApiKeys,
  useCreateApiKey,
  useRevokeApiKey,
  useRotateApiKey,
  useTeams,
} from "@/hooks/use-workspace";
import type { ApiKeyAccess, ApiKeyRow } from "@/hooks/workspace/api-keys";
import { ApiError } from "@/lib/api/client";
import { bind, bindSelect, fieldError, useFormik, yup } from "@/lib/forms";

const keySchema = yup.object({
  name: yup
    .string()
    .trim()
    .required("Name the key so you can tell it apart later")
    .max(80, "Use at most 80 characters"),
  access: yup.string().required("Choose what this key can do"),
  expires: yup.string().required("Choose when the key stops working"),
});

/** Values are days; "never" sends no `expires_in_days`. */
const EXPIRES: { value: string; label: string }[] = [
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "365", label: "1 year" },
  { value: "never", label: "Never" },
];
const expiresInDays = (v: string) => (v === "never" || v === "keep" ? undefined : Number(v));

const DAY_MS = 24 * 60 * 60 * 1000;

type Expiry =
  | { kind: "none" }
  | { kind: "expired"; date: string | null }
  | { kind: "soon"; days: number }
  | { kind: "later"; date: string | null };

/** Expired is worked out from the date: the server keeps `revoked_at` null for it. */
function expiryOf(k: ApiKeyRow, now: number): Expiry {
  if (!k.expires_at) return { kind: "none" };
  const t = new Date(k.expires_at).getTime();
  if (Number.isNaN(t)) return { kind: "none" };
  if (t <= now) return { kind: "expired", date: when(k.expires_at) };
  const days = Math.ceil((t - now) / DAY_MS);
  return days <= 7 ? { kind: "soon", days } : { kind: "later", date: when(k.expires_at) };
}

const ACCESS: { value: ApiKeyAccess; label: string; help: string }[] = [
  { value: "read", label: "Read only", help: "Can only read (GET)." },
  {
    value: "read_write",
    label: "Read and write",
    help: "Also tickets, customers, notes, tags, tasks, time and customer messages.",
  },
  {
    value: "admin",
    label: "Admin",
    help: "Also teams, ticket types, saved replies, macros, rules and the help center.",
  },
  {
    value: "ai_agent",
    label: "AI agent",
    help: "Can read these teams' tickets and propose replies, notes and field changes. Can't send anything or change settings.",
  },
];
const accessLabel = (a?: string) => ACCESS.find((x) => x.value === a)?.label ?? a ?? null;

function when(iso?: string | null) {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d.toLocaleDateString();
}

export function ApiKeysView() {
  const keys = useApiKeys();
  const revoke = useRevokeApiKey();
  const { ask, dialog: confirmDialog } = useConfirm();
  const teams = useTeams();
  const teamName = (id: string) => teams.data?.find((t) => t.id === id)?.name ?? id;
  const [creating, setCreating] = useState(false);
  const [shown, setShown] = useState<string | null>(null);
  const [rotating, setRotating] = useState<ApiKeyRow | null>(null);
  const meId = useMe().data?.id;
  const [now] = useState(() => Date.now());

  return (
    <div>
      <div className="mb-4 flex items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">
          API keys let your own systems call CeDesk. A key is shown once, when you make it.
        </p>
        <Button onClick={() => setCreating(true)}>
          <Plus className="size-4" /> Make API key
        </Button>
      </div>

      {keys.isPending ? (
        <Skeleton className="h-32" />
      ) : keys.isError ? (
        <LoadError error={keys.error} />
      ) : keys.data.length === 0 ? (
        <Card>
          <EmptyState icon={<KeyRound className="size-6" />} title="No API keys yet">
            Make a key to connect your own tools.
          </EmptyState>
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-border">
            {keys.data.map((k) => {
              const hint = k.hint ?? (k.prefix ? `${k.prefix}…` : k.last4 ? `…${k.last4}` : null);
              const created = when(k.created_at);
              const used = when(k.last_used_at);
              const revokedOn = when(k.revoked_at);
              const isRevoked = !!k.revoked_at;
              const access = accessLabel(k.access);
              const expiry = expiryOf(k, now);
              const isExpired = !isRevoked && expiry.kind === "expired";
              const canRotate = !isRevoked && !!meId && k.created_by === meId;
              return (
                <li
                  key={k.id}
                  className={`flex flex-wrap items-center gap-3 px-4 py-3 ${isRevoked ? "bg-surface-2/50 opacity-60" : ""}`}
                >
                  <div className="min-w-0 flex-1 basis-60">
                    <div className="truncate text-sm font-semibold">
                      {k.name || "Untitled key"}
                      {access && (
                        <span className="ml-2 rounded-full bg-surface-2 px-2 py-0.5 text-xs font-medium text-muted-foreground">
                          {access}
                        </span>
                      )}
                      {k.access === "ai_agent" && (
                        <span className="ml-2 rounded-full bg-surface-2 px-2 py-0.5 text-xs font-medium text-muted-foreground">
                          {k.team_ids?.length ? k.team_ids.map(teamName).join(", ") : "All teams"}
                        </span>
                      )}
                      {isRevoked && (
                        <span className="ml-2 rounded-full bg-surface-2 px-2 py-0.5 text-xs font-medium text-danger">
                          Revoked
                        </span>
                      )}
                      {isExpired && (
                        <span className="ml-2 rounded-full bg-danger-soft px-2 py-0.5 text-xs font-medium text-danger">
                          Expired
                        </span>
                      )}
                    </div>
                    <div className="mt-0.5 text-xs text-muted-foreground">
                      {hint && <span className="font-mono">{hint}</span>}
                      {k.created_by_name && (
                        <span>
                          {hint ? " · " : ""}By {k.created_by_name}
                        </span>
                      )}
                      {created && (
                        <span>
                          {hint ? " · " : ""}Made {created}
                        </span>
                      )}
                      {" · "}
                      {used ? `Last used ${used}` : "Never used"}
                      {!isRevoked && <ExpiryText expiry={expiry} />}
                      {isRevoked && (
                        <span>
                          {" · "}Revoked{revokedOn ? ` ${revokedOn}` : ""}
                          {k.revoked_by_name ? ` by ${k.revoked_by_name}` : ""}
                        </span>
                      )}
                    </div>
                  </div>
                  {canRotate && (
                    <Button size="sm" variant="ghost" onClick={() => setRotating(k)}>
                      <RefreshCw className="size-3.5" /> Rotate
                    </Button>
                  )}
                  {!isRevoked && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={revoke.isPending}
                      onClick={() =>
                        ask({
                          title: "Revoke this key?",
                          message: `Revoke “${k.name || "this key"}”? Anything using it stops working at once.`,
                          confirmLabel: "Revoke",
                          run: () =>
                            revoke.mutate(k.id, {
                              onSuccess: () => toast.success("API key revoked"),
                              onError: (e) =>
                                toast.error(
                                  e instanceof ApiError ? e.userMessage : "Couldn't revoke",
                                ),
                            }),
                        })
                      }
                    >
                      <Trash2 className="size-3.5" /> Revoke
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        </Card>
      )}

      <Dialog open={creating} onClose={() => setCreating(false)} title="Make API key">
        {creating && (
          <KeyForm
            onClose={() => setCreating(false)}
            onCreated={(secret) => {
              setCreating(false);
              setShown(secret);
            }}
          />
        )}
      </Dialog>
      <Dialog open={rotating !== null} onClose={() => setRotating(null)} title="Rotate this key?">
        {rotating && (
          <RotateForm
            apiKey={rotating}
            onClose={() => setRotating(null)}
            onGone={() => void keys.refetch()}
            onRotated={(secret) => {
              setRotating(null);
              setShown(secret);
            }}
          />
        )}
      </Dialog>
      <SecretDialog
        title="Your new API key"
        noun="API key"
        secret={shown}
        onClose={() => setShown(null)}
      />
      {confirmDialog}
    </div>
  );
}

function KeyForm({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (secret: string) => void;
}) {
  const create = useCreateApiKey();
  const [srv, setSrv] = useState<Record<string, string>>({});
  const teams = useTeams();
  const [teamIds, setTeamIds] = useState<string[]>([]);
  const form = useFormik({
    initialValues: { name: "", access: "" as ApiKeyAccess | "", expires: "90" },
    validationSchema: keySchema,
    onSubmit: (v) => {
      setSrv({});
      create.mutate(
        {
          name: v.name.trim(),
          access: v.access as ApiKeyAccess,
          // None ticked means every team. Only AI agent keys may carry teams (else 422).
          ...(v.access === "ai_agent" ? { team_ids: teamIds } : {}),
          // "Never" leaves the field out: the key works until it is revoked.
          ...(expiresInDays(v.expires) !== undefined
            ? { expires_in_days: expiresInDays(v.expires) }
            : {}),
        },
        {
          onSuccess: (r) => {
            const secret = r.key ?? r.token ?? r.secret;
            if (secret) onCreated(secret);
            else {
              toast.success("API key made");
              onClose();
            }
          },
          onError: (err) => setSrv(fieldErrors(err)),
        },
      );
    },
  });
  const access = form.values.access;

  return (
    <form noValidate className="space-y-4" onSubmit={form.handleSubmit}>
      <Field
        label="Name"
        htmlFor="ak-name"
        error={fieldError(form, "name") ?? srv.name}
        hint="For example “Billing sync”."
      >
        <Input id="ak-name" {...bind(form, "name")} maxLength={80} />
      </Field>
      <Field
        label="Access level"
        htmlFor="ak-access"
        error={fieldError(form, "access") ?? srv.access}
        hint={
          ACCESS.find((x) => x.value === access)?.help ??
          "At every level the key acts as you, and never reaches sign-in, members, security, SSO, imports or API keys."
        }
      >
        <Select
          id="ak-access"
          {...bindSelect(form, "access")}
          options={[
            { value: "", label: "Choose…" },
            ...ACCESS.map((x) => ({ value: x.value, label: x.label })),
          ]}
        />
      </Field>
      <Field
        label="Expires"
        htmlFor="ak-expires"
        error={fieldError(form, "expires") ?? srv.expires_in_days}
        hint="The key stops working after this. You can rotate it before then."
      >
        <Select
          id="ak-expires"
          {...bindSelect(form, "expires")}
          searchable={false}
          options={EXPIRES}
        />
      </Field>
      {access === "ai_agent" && (
        <fieldset className="space-y-1.5">
          <legend className="text-[13px] font-medium text-foreground-2">Teams</legend>
          <p className="text-xs text-muted-foreground">
            The agent reads only these teams&apos; tickets. None ticked means every team.{" "}
            Developers: see the AI agent contract (docs/developers/10-ai-agent-contract-v1.md) for
            how to connect one.
          </p>
          <div className="max-h-40 space-y-1 overflow-y-auto rounded-lg border border-border p-2">
            {(teams.data ?? []).map((t) => (
              <label key={t.id} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  className="size-4"
                  checked={teamIds.includes(t.id)}
                  onChange={(e) =>
                    setTeamIds((ids) =>
                      e.target.checked ? [...ids, t.id] : ids.filter((x) => x !== t.id),
                    )
                  }
                />
                {t.name}
              </label>
            ))}
          </div>
        </fieldset>
      )}
      <p className="text-xs text-muted-foreground">
        The key is shown once, right after you make it. Copy it then.
      </p>
      <FormError message={srv._form} />
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" loading={create.isPending}>
          Make key
        </Button>
      </div>
    </form>
  );
}

function ExpiryText({ expiry }: { expiry: Expiry }) {
  switch (expiry.kind) {
    case "none":
      return <span>{" · "}No end date</span>;
    case "expired":
      return <span>{` · Expired${expiry.date ? ` ${expiry.date}` : ""}`}</span>;
    case "soon":
      return (
        <span>
          {" · "}
          <span className="font-medium text-warning">
            Expires in {expiry.days} {expiry.days === 1 ? "day" : "days"}
          </span>
        </span>
      );
    case "later":
      return <span>{` · Expires${expiry.date ? ` ${expiry.date}` : " later"}`}</span>;
  }
}

function RotateForm({
  apiKey,
  onClose,
  onGone,
  onRotated,
}: {
  apiKey: ApiKeyRow;
  onClose: () => void;
  /** The key was deleted or revoked meanwhile: reload the list. */
  onGone: () => void;
  onRotated: (secret: string) => void;
}) {
  const rotate = useRotateApiKey();
  const [error, setError] = useState<string | null>(null);
  // Read when the dialog opens: a key can expire while the list is on screen.
  const [expired] = useState(() => expiryOf(apiKey, Date.now()).kind === "expired");
  // An expired key needs a new end date, so "keep" is not offered for it.
  const options = [
    ...(expired
      ? []
      : [
          { value: "keep", label: apiKey.expires_at ? "Keep the current end date" : "No end date" },
        ]),
    ...EXPIRES.filter((x) => x.value !== "never"),
  ];
  const [expires, setExpires] = useState(expired ? "90" : "keep");

  const submit = () => {
    if (rotate.isPending) return;
    setError(null);
    rotate.mutate(
      { id: apiKey.id, expires_in_days: expiresInDays(expires) },
      {
        onSuccess: (r) => {
          const secret = r.key ?? r.token ?? r.secret;
          if (secret) onRotated(secret);
          else {
            toast.success("API key rotated");
            onClose();
          }
        },
        onError: (e) => {
          if (e instanceof ApiError) {
            if (e.status === 404 || e.status === 409) onGone();
            setError(e.fieldMessage("expires_in_days") ?? e.userMessage);
          } else setError("Couldn't rotate the key.");
        },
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
      <p className="text-sm">
        “{apiKey.name || "This key"}” gets a new secret. The old one stops working at once, so
        anything using it must be updated.
      </p>
      <Field label="Expires" htmlFor="ak-rotate-expires">
        <Select
          id="ak-rotate-expires"
          searchable={false}
          value={expires}
          onChange={(e) => setExpires(e.target.value)}
          options={options}
        />
      </Field>
      <FormError message={error ?? undefined} />
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" loading={rotate.isPending} disabled={rotate.isPending}>
          Rotate
        </Button>
      </div>
    </form>
  );
}
