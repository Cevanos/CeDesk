"use client";

import { ArrowLeft, Mail } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { CopyButton } from "@/components/ui/copy-button";
import { Dialog } from "@/components/ui/overlay";
import { Button, Spinner } from "@/components/ui/primitives";
import { FormError, fieldErrors } from "@/components/workspace/list-shared";
import { Capabilities, TestOutcome } from "@/components/workspace/provider-capabilities";
import { ConnectInfo } from "@/components/workspace/provider-connect";
import {
  InboundFields,
  SendingFields,
  type ProviderDraft,
  type SetDraft,
} from "@/components/workspace/provider-fields";
import { useSaveProvider, useTestProvider } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type {
  CatalogEntry,
  InboundMode,
  ProviderBody,
  ProviderOut,
  ProviderTestResult,
} from "@/lib/api/email-provider-types";
import { generatePassword, kindLabel, maskedHint, sortCatalog } from "@/lib/email-provider";

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));
const strMap = (o: Record<string, unknown> | null | undefined) =>
  Object.fromEntries(Object.entries(o ?? {}).map(([k, v]) => [k, str(v)]));

/** Starting values for a kind (new) or a stored provider (edit). */
export function initialDraft(
  kind: string,
  catalog: CatalogEntry | undefined,
  existing?: ProviderOut | null,
): ProviderDraft {
  const modes = catalog?.inbound_modes ?? [];
  const fallbackMode = (
    modes.includes("forward") ? "forward" : (modes[0] ?? "none")
  ) as InboundMode;
  const defaults: Record<string, Record<string, string>> = {
    ses: { auth: "role" },
    zoho: { account: "organization" },
    mailgun: { region: "us" },
    postmark: { message_stream: "outbound" },
    smtp: { security: "starttls" },
  };
  return {
    name: existing?.name ?? "",
    config: existing ? strMap(existing.config) : { ...(defaults[kind] ?? {}) },
    secret: "",
    inbound_mode: ((existing?.inbound_mode as InboundMode) ?? fallbackMode) as InboundMode,
    inbound_config: existing
      ? strMap(existing.inbound_config)
      : kind === "smtp"
        ? { port: "993", folder: "INBOX" }
        : {},
    inbound_secret: "",
    is_default: existing?.is_default ?? false,
  };
}

/** Number-typed config fields, and values that are only sent when filled in. */
const NUMBERS = new Set(["port"]);
const READ_ONLY = new Set(["external_id"]);
function toConfig(c: Record<string, string>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(c)) {
    if (READ_ONLY.has(k)) continue;
    const t = v.trim();
    if (t === "") continue;
    out[k] = NUMBERS.has(k) ? Number(t) : t;
  }
  return out;
}

/** The body for a create, or only what changed for an edit. */
export function buildBody(
  kind: string,
  d: ProviderDraft,
  existing?: ProviderOut | null,
): ProviderBody {
  const config = toConfig(d.config);
  const inbound_config = toConfig(d.inbound_config);
  if (!existing) {
    return {
      kind,
      name: d.name.trim(),
      config,
      ...(d.secret ? { secret: d.secret } : {}),
      inbound_mode: d.inbound_mode,
      inbound_config,
      ...(d.inbound_secret ? { inbound_secret: d.inbound_secret } : {}),
      is_default: d.is_default,
    };
  }
  const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
  const body: ProviderBody = {};
  if (d.name.trim() !== existing.name) body.name = d.name.trim();
  if (!same(config, toConfig(strMap(existing.config)))) body.config = config;
  if (d.secret) body.secret = d.secret;
  if (d.inbound_mode !== existing.inbound_mode) body.inbound_mode = d.inbound_mode;
  if (!same(inbound_config, toConfig(strMap(existing.inbound_config))))
    body.inbound_config = inbound_config;
  if (d.inbound_secret) body.inbound_secret = d.inbound_secret;
  return body;
}

type Step = "kind" | "sending" | "inbound" | "connect" | "test" | "apply";
const STEP_TITLE: Record<Step, string> = {
  kind: "Choose a provider",
  sending: "Sending settings",
  inbound: "Email in",
  connect: "Connect it at the provider",
  test: "Test the connection",
  apply: "Where it applies",
};
const STEP_ORDER: Step[] = ["kind", "sending", "inbound", "connect", "test", "apply"];

/** The add wizard (new) and the edit form (an existing provider). */
export function ProviderDialog({
  open,
  existing,
  catalog,
  onClose,
}: {
  open: boolean;
  /** `null` = add a new provider. */
  existing: ProviderOut | null;
  catalog: CatalogEntry[];
  onClose: () => void;
}) {
  if (!open) return null;
  return existing ? (
    <Dialog open onClose={onClose} title={`Edit ${existing.name}`} className="sm:max-w-xl">
      <EditForm key={existing.id} existing={existing} catalog={catalog} onClose={onClose} />
    </Dialog>
  ) : (
    <Dialog open onClose={onClose} title="Add email provider" className="sm:max-w-xl">
      <Wizard catalog={catalog} onClose={onClose} />
    </Dialog>
  );
}

function errorMap(err: unknown): Record<string, string> {
  const m = fieldErrors(err);
  if (!Object.keys(m).length && err instanceof ApiError) return { _form: err.userMessage };
  return m;
}

/** A Microsoft 365 host is refused with a sentence pointing to "Connect Microsoft 365". */
function MicrosoftHint({ message }: { message?: string }) {
  if (!message || !/microsoft/i.test(message)) return null;
  return (
    <p className="text-sm">
      <Link href="/settings/email" className="text-primary-ink underline underline-offset-2">
        Go to support addresses to connect Microsoft 365
      </Link>
    </p>
  );
}

function Wizard({ catalog, onClose }: { catalog: CatalogEntry[]; onClose: () => void }) {
  const save = useSaveProvider();
  const test = useTestProvider();
  const [step, setStep] = useState<Step>("kind");
  const [kind, setKind] = useState("");
  const [draft, setDraft] = useState<ProviderDraft>(() => initialDraft("", undefined));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState<ProviderOut | null>(null);
  const [result, setResult] = useState<ProviderTestResult | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const entry = catalog.find((c) => c.kind === kind);
  const set: SetDraft = (p) => setDraft((d) => ({ ...d, ...p }));
  const sorted = useMemo(() => sortCatalog(catalog), [catalog]);

  // Focus moves to each step's heading.
  useEffect(() => heading.current?.focus(), [step]);

  const go = (s: Step) => {
    setErrors({});
    setStep(s);
  };

  const pick = (k: string) => {
    setKind(k);
    setDraft(
      initialDraft(
        k,
        catalog.find((c) => c.kind === k),
      ),
    );
    go("sending");
  };

  const create = () => {
    setErrors({});
    const withDefault = { ...buildBody(kind, draft), is_default: false };
    save.mutate(withDefault, {
      onSuccess: (p) => {
        setSaved(p);
        go("connect");
      },
      onError: (e) => {
        const m = errorMap(e);
        setErrors(m);
        // Show the sending step again when the mistake was in it.
        if (Object.keys(m).some((k) => k === "name" || k === "secret" || k.startsWith("config")))
          setStep("sending");
      },
    });
  };

  const runTest = () => {
    if (!saved) return;
    setResult(null);
    test.mutate(saved.id, {
      onSuccess: (r) => {
        setResult(r);
        setSaved(r.provider);
      },
      onError: (e) =>
        setResult({
          ok: false,
          code: e instanceof ApiError ? e.code : null,
          message: e instanceof ApiError ? e.userMessage : "The test failed.",
          provider: saved,
        }),
    });
  };

  // The test runs by itself once the provider is saved.
  const tested = useRef(false);
  useEffect(() => {
    if (step === "test" && saved && !tested.current) {
      tested.current = true;
      runTest();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, saved]);

  const index = STEP_ORDER.indexOf(step);

  return (
    <div className="space-y-4">
      <div>
        <p className="text-xs text-muted-foreground">
          Step {index + 1} of {STEP_ORDER.length}
          {kind ? ` · ${kindLabel(kind, catalog)}` : ""}
        </p>
        <h3 ref={heading} tabIndex={-1} className="text-base font-semibold outline-none">
          {STEP_TITLE[step]}
        </h3>
      </div>

      {step === "kind" && (
        <ul className="grid gap-2 sm:grid-cols-2">
          {sorted.map((c) => (
            <li key={c.kind}>
              <button
                type="button"
                onClick={() => pick(c.kind)}
                className="flex h-full w-full items-center gap-3 rounded-xl border border-border bg-surface p-3 text-left transition-colors hover:border-primary hover:bg-surface-2 focus-visible:ring-4 focus-visible:ring-primary/20 focus-visible:outline-none"
              >
                <span className="grid size-9 place-items-center rounded-lg bg-primary-soft text-primary-ink">
                  <Mail className="size-4" aria-hidden />
                </span>
                <span className="text-sm font-medium">{c.label || kindLabel(c.kind)}</span>
              </button>
            </li>
          ))}
        </ul>
      )}

      {step === "sending" && (
        <form
          noValidate
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (!draft.name.trim()) return setErrors({ name: "Enter a name" });
            go("inbound");
          }}
        >
          <SendingFields catalog={entry} kind={kind} draft={draft} set={set} errors={errors} />
          <FormError message={errors._form} />
          <MicrosoftHint message={errors._form} />
          <Nav onBack={() => go("kind")} next="Next" />
        </form>
      )}

      {step === "inbound" && (
        <form
          noValidate
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            create();
          }}
        >
          <InboundFields
            catalog={entry}
            kind={kind}
            draft={draft}
            set={set}
            errors={errors}
            onGenerate={() => set({ inbound_secret: generatePassword() })}
          />
          <FormError message={errors._form} />
          <MicrosoftHint message={errors._form} />
          <Nav onBack={() => go("sending")} next="Save" loading={save.isPending} />
        </form>
      )}

      {step === "connect" && saved && (
        <div className="space-y-4">
          <SesExternalId provider={saved} />
          <ConnectInfo provider={saved} password={draft.inbound_secret} />
          <div className="flex justify-end">
            <Button onClick={() => go("test")}>Test the connection</Button>
          </div>
        </div>
      )}

      {step === "test" && saved && (
        <div className="space-y-3">
          {test.isPending && (
            <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
              <Spinner /> Testing… this can take up to 30 seconds.
            </p>
          )}
          {result && <TestOutcome result={result} />}
          <Capabilities provider={saved} />
          <p className="text-xs text-muted-foreground">
            The test sends nothing. To send a real one, use “Send test” on a support address.
          </p>
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={runTest} disabled={test.isPending}>
              Test again
            </Button>
            <Button onClick={() => go("apply")}>Continue</Button>
          </div>
        </div>
      )}

      {step === "apply" && saved && <Apply provider={saved} onClose={onClose} />}
    </div>
  );
}

function Nav({ onBack, next, loading }: { onBack: () => void; next: string; loading?: boolean }) {
  return (
    <div className="flex justify-between gap-2">
      <Button variant="ghost" onClick={onBack}>
        <ArrowLeft className="size-4" aria-hidden /> Back
      </Button>
      <Button type="submit" loading={loading}>
        {next}
      </Button>
    </div>
  );
}

/** SES with a role: the external id goes into the role's trust policy in AWS. */
function SesExternalId({ provider }: { provider: ProviderOut }) {
  const id = str(provider.config?.external_id);
  if (provider.kind !== "ses" || !id) return null;
  return (
    <div className="rounded-lg border border-border bg-surface-2/50 p-3">
      <p className="text-[13px] font-medium">External id</p>
      <div className="mt-1 flex items-center gap-1 rounded-lg bg-surface-2 py-1.5 pr-1 pl-3">
        <code className="min-w-0 flex-1 font-mono text-xs break-all">{id}</code>
        <CopyButton text={id} label="Copy external id" />
      </div>
      <p className="mt-1.5 text-xs text-muted-foreground">
        Add this external id to the role&apos;s trust policy in AWS, then Test.
      </p>
    </div>
  );
}

function Apply({ provider, onClose }: { provider: ProviderOut; onClose: () => void }) {
  const save = useSaveProvider();
  return (
    <div className="space-y-3">
      <div className="rounded-xl border border-border p-3">
        <p className="text-sm font-medium">Make default</p>
        <p className="mt-0.5 text-xs text-muted-foreground">
          All addresses without their own choice send through {provider.name}.
        </p>
        <Button
          className="mt-2"
          size="sm"
          loading={save.isPending}
          onClick={() =>
            save.mutate(
              { id: provider.id, is_default: true },
              {
                onSuccess: () => {
                  toast.success(`${provider.name} is now the default`);
                  onClose();
                },
                onError: (e) =>
                  toast.error(e instanceof ApiError ? e.userMessage : "Couldn't save"),
              },
            )
          }
        >
          Make default
        </Button>
      </div>
      <div className="rounded-xl border border-border p-3">
        <p className="text-sm font-medium">Choose addresses</p>
        <p className="mt-0.5 text-xs text-muted-foreground">
          Pick this provider per support address, under “Send through” in Addresses.
        </p>
        <Button className="mt-2" size="sm" variant="outline" onClick={onClose}>
          Done, I&apos;ll choose addresses
        </Button>
      </div>
    </div>
  );
}

function EditForm({
  existing,
  catalog,
  onClose,
}: {
  existing: ProviderOut;
  catalog: CatalogEntry[];
  onClose: () => void;
}) {
  const save = useSaveProvider();
  const test = useTestProvider();
  const entry = catalog.find((c) => c.kind === existing.kind);
  const [draft, setDraft] = useState(() => initialDraft(existing.kind, entry, existing));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [current, setCurrent] = useState(existing);
  const [changed, setChanged] = useState(false);
  const set: SetDraft = (p) => setDraft((d) => ({ ...d, ...p }));

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setErrors({});
    const body = buildBody(existing.kind, draft, existing);
    if (!Object.keys(body).length) return onClose();
    save.mutate(
      { id: existing.id, ...body },
      {
        onSuccess: (p) => {
          toast.success("Provider saved");
          setCurrent(p);
          // A changed connection makes it unverified: offer a test right away.
          if (p.status === "unverified" || body.config || body.secret) setChanged(true);
          else onClose();
        },
        onError: (err) => setErrors(errorMap(err)),
      },
    );
  };

  if (changed)
    return (
      <div className="space-y-3">
        <p className="text-sm text-muted-foreground">
          Saved. Because the connection changed, test it now.
        </p>
        {test.data && <TestOutcome result={test.data} />}
        {test.isPending && (
          <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
            <Spinner /> Testing…
          </p>
        )}
        <Capabilities provider={test.data?.provider ?? current} />
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Close
          </Button>
          <Button loading={test.isPending} onClick={() => test.mutate(existing.id)}>
            Test
          </Button>
        </div>
      </div>
    );

  return (
    <form noValidate className="space-y-6" onSubmit={submit}>
      {existing.status === "error" && existing.status_message && (
        <p role="alert" className="rounded-lg bg-danger-soft p-3 text-sm text-danger">
          {existing.status_code === "cannot_open_secret" ? "Enter the password/key again. " : ""}
          {existing.status_message}
        </p>
      )}
      <SesExternalId provider={current} />
      <SendingFields
        catalog={entry}
        kind={existing.kind}
        draft={draft}
        set={set}
        existing={existing}
        errors={errors}
      />
      <section aria-labelledby="pv-in-h" className="space-y-3 border-t border-border pt-4">
        <h3 id="pv-in-h" className="text-sm font-semibold">
          Email in
        </h3>
        <InboundFields
          catalog={entry}
          kind={existing.kind}
          draft={draft}
          set={set}
          existing={existing}
          errors={errors}
          onGenerate={() => set({ inbound_secret: generatePassword() })}
        />
      </section>
      <section aria-labelledby="pv-conn-h" className="space-y-3 border-t border-border pt-4">
        <h3 id="pv-conn-h" className="text-sm font-semibold">
          Connect it at the provider
        </h3>
        <ConnectInfo provider={current} password={draft.inbound_secret} />
        {existing.inbound_secret_hint && (
          <p className="text-xs text-muted-foreground">
            Stored email-in secret: {maskedHint(existing.inbound_secret_hint)}
          </p>
        )}
      </section>
      <FormError message={errors._form} />
      <MicrosoftHint message={errors._form} />
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" loading={save.isPending}>
          Save
        </Button>
      </div>
    </form>
  );
}
