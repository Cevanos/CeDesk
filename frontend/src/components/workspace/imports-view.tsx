"use client";

import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ClipboardList,
  FileUp,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { ImportMapping, cleanMap, type SourceMap } from "@/components/ai/import-mapping";
import { PasswordInput } from "@/components/auth/password-input";
import { useConfirm } from "@/components/ui/confirm";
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
import { Switch } from "@/components/ui/switch";
import { ImportCredentialStatus } from "@/components/workspace/imports-credential-status";
import {
  ImportFieldPlan,
  openDecisions,
  planWithDefaults,
} from "@/components/workspace/imports-field-plan";
import { FreshdeskKeyInfo } from "@/components/workspace/imports-freshdesk-key";
import { GorgiasExport } from "@/components/workspace/imports-gorgias-export";
import { IntercomExport } from "@/components/workspace/imports-intercom-export";
import { OAuthConnect, useOAuthAvailable } from "@/components/workspace/imports-oauth";
import { ImportRules } from "@/components/workspace/imports-rules";
import {
  conflictMessage,
  FailuresList,
  RunReport,
  UpdateCredentials,
} from "@/components/workspace/imports-run-extras";
import {
  KINDS,
  SOURCES,
  SourceIcon,
  label,
  type FieldDef,
  type SourceDef,
} from "@/components/workspace/imports-sources";
import { ZendeskExport } from "@/components/workspace/imports-zendesk-export";
import { FormError, LoadError } from "@/components/workspace/list-shared";
import { CutoverDialog, PreMigrationDialog } from "@/components/workspace/migration-readiness";
import {
  useCloseImportConnection,
  useConnectImport,
  useDiscoverImport,
  useFinishImportOAuth,
  useDryRunImport,
  useImportConnection,
  useImportHistory,
  useImportRun,
  useResumeImport,
  useStartImport,
  useSyncNow,
  useSyncStop,
  useTeams,
  useUploadImportCsv,
} from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type { FieldChoice, StatusTarget, Upload } from "@/lib/api/import-types";
import type { ImportKind, ImportRun } from "@/lib/api/types";
import { fieldError, useFormik } from "@/lib/forms";
import { oauthResultMessage, parseOAuthFinish } from "@/lib/import-oauth";
import { cn, formatDateTime } from "@/lib/utils";

type Stage =
  | { name: "source" }
  | { name: "finishing"; source: SourceDef }
  | { name: "connect"; source: SourceDef | "csv"; notice?: string; pickOrg?: boolean }
  | {
      name: "plan";
      connectionId: string;
      source: string;
      account: string | null;
      /** Built from uploaded files: no token, so no syncing. */
      fromFiles?: boolean;
    }
  | { name: "run"; runId: string; connectionId: string | null; fromFiles?: boolean };

export function ImportsView() {
  const [tab, setTab] = useState<"new" | "history">("new");
  return (
    <div className="space-y-5">
      <div>
        <h2 className="hidden text-lg font-semibold tracking-tight lg:block">Imports</h2>
        <p className="text-sm text-muted-foreground">
          Bring contacts, tickets, help articles and saved replies over from another help desk.
        </p>
      </div>
      <div
        role="tablist"
        aria-label="Imports"
        className="inline-flex rounded-xl border border-border bg-surface-2 p-1"
      >
        {(["new", "history"] as const).map((t) => (
          <button
            key={t}
            role="tab"
            aria-selected={tab === t}
            onClick={() => setTab(t)}
            className={cn(
              "rounded-lg px-3 py-1.5 text-[13px] font-semibold transition-all",
              tab === t
                ? "bg-surface text-foreground shadow-card ring-1 ring-border"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {t === "new" ? "New import" : "History"}
          </button>
        ))}
      </div>
      {tab === "new" ? <Wizard onHistory={() => setTab("history")} /> : <History />}
    </div>
  );
}

function Wizard({ onHistory }: { onHistory: () => void }) {
  const [stage, setStage] = useState<Stage>({ name: "source" });
  const reset = () => setStage({ name: "source" });

  const finish = useFinishImportOAuth();

  // Back from the vendor's sign-in page: ?import_oauth=<result>&source=<id>[&connection=<id>].
  // The outcome of a connection is read from the server's answer.
  // `finish` carries a one-time code in the #fragment: post it once, with the usual sign-in.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const result = params.get("import_oauth");
    if (!result) return;
    const sourceId = params.get("source");
    const pending = parseOAuthFinish(window.location.search, window.location.hash);
    // Clean the address bar first so the code never stays in history or a copied link.
    for (const k of ["import_oauth", "source", "connection"]) params.delete(k);
    const rest = params.toString();
    window.history.replaceState(null, "", window.location.pathname + (rest ? `?${rest}` : ""));
    const def = SOURCES.find((x) => x.id === sourceId);
    if (!def) return;

    const showNotice = (r: string) =>
      setStage({
        name: "connect",
        source: def,
        notice: oauthResultMessage(r, def.label),
        pickOrg: r === "pick_org",
      });

    if (result === "finish") {
      if (!pending) {
        showNotice("expired");
        return;
      }
      // eslint-disable-next-line react-hooks/set-state-in-effect -- one-time read of the URL after the redirect
      setStage({ name: "finishing", source: def });
      finish.mutate(
        {
          source: pending.source,
          state: pending.state,
          code: pending.code,
          location: pending.location,
        },
        {
          onSuccess: (r) => {
            if (r.result === "connected" && r.connectionId) {
              toast.success(oauthResultMessage(r.result, def.label));
              setStage({
                name: "plan",
                connectionId: r.connectionId,
                source: def.id,
                account: null,
              });
              return;
            }
            showNotice(r.result);
          },
          onError: (e) => {
            if (e instanceof ApiError && e.status === 403) {
              toast.error("You can't change settings.");
              setStage({ name: "source" });
              return;
            }
            showNotice("try_again");
          },
        },
      );
      return;
    }
    // "connected" is only shown after the finish request.
    showNotice(result === "connected" ? "try_again" : result);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runs once, on landing
  }, []);

  if (stage.name === "finishing") {
    return (
      <div role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="size-4 animate-spin" /> Finishing the {stage.source.label} sign-in…
      </div>
    );
  }
  if (stage.name === "source") {
    return (
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[...SOURCES, null].map((s) => (
          <button
            key={s?.id ?? "csv"}
            type="button"
            onClick={() => setStage({ name: "connect", source: s ?? "csv" })}
            className="flex items-center gap-3 rounded-2xl border border-border bg-surface p-4 text-left shadow-card transition-all hover:-translate-y-0.5 hover:border-border-strong hover:shadow-pop"
          >
            <SourceIcon id={s?.id ?? "csv"} />
            <span className="min-w-0">
              <span className="block font-semibold">{s?.label ?? "CSV file"}</span>
              <span className="mt-0.5 block text-xs text-muted-foreground">
                {s?.id === "zendesk"
                  ? "Upload an export"
                  : s?.id === "intercom"
                    ? "Upload an export or connect"
                    : s?.id === "gorgias"
                      ? "Upload exported files"
                      : s?.id === "freshdesk"
                        ? "Connect with a service account"
                        : s?.id === "helpscout" || s?.id === "hubspot" || s?.id === "zoho"
                          ? "Connect with sign-in or a key"
                          : s
                            ? "Connect with a key"
                            : "Upload a spreadsheet"}
              </span>
            </span>
          </button>
        ))}
      </div>
    );
  }
  if (stage.name === "connect") {
    return stage.source === "csv" ? (
      <CsvStep
        onBack={reset}
        onDone={(c) =>
          setStage({ name: "plan", connectionId: c.id, source: "csv", account: c.label ?? null })
        }
      />
    ) : stage.source.id === "intercom" ? (
      <IntercomStart
        def={stage.source}
        onBack={reset}
        onDone={(c, fromFiles) =>
          setStage({
            name: "plan",
            connectionId: c.id,
            source: "intercom",
            account: c.label ?? null,
            fromFiles,
          })
        }
      />
    ) : stage.source.id === "gorgias" ? (
      <GorgiasStart
        def={stage.source}
        onBack={reset}
        onDone={(c, fromFiles) =>
          setStage({
            name: "plan",
            connectionId: c.id,
            source: "gorgias",
            account: c.label ?? null,
            fromFiles,
          })
        }
      />
    ) : stage.source.id === "zendesk" ? (
      <ZendeskStart
        onBack={reset}
        onDone={(c) =>
          setStage({
            name: "plan",
            connectionId: c.id,
            source: "zendesk",
            account: c.label ?? null,
          })
        }
      />
    ) : (
      <ConnectStep
        def={stage.source}
        notice={stage.notice}
        pickOrg={stage.pickOrg}
        onBack={reset}
        onDone={(c) =>
          setStage({
            name: "plan",
            connectionId: c.id,
            source: stage.source === "csv" ? "csv" : stage.source.id,
            account: c.label ?? null,
          })
        }
      />
    );
  }
  if (stage.name === "plan") {
    return (
      <PlanStep
        key={stage.connectionId}
        connectionId={stage.connectionId}
        source={stage.source}
        account={stage.account}
        fromFiles={stage.fromFiles}
        onBack={reset}
        onStarted={(runId) =>
          setStage({
            name: "run",
            runId,
            connectionId: stage.connectionId,
            fromFiles: stage.fromFiles,
          })
        }
      />
    );
  }
  return (
    <RunStep
      runId={stage.runId}
      connectionId={stage.connectionId}
      fromFiles={stage.fromFiles}
      onAgain={reset}
      onHistory={onHistory}
    />
  );
}

function StepHeader({
  title,
  onBack,
  icon,
}: {
  title: string;
  onBack: () => void;
  icon?: React.ReactNode;
}) {
  return (
    <div className="flex items-center gap-2">
      <Button variant="ghost" size="sm" onClick={onBack}>
        <ArrowLeft className="size-4" /> Back
      </Button>
      {icon}
      <h3 className="text-base font-semibold">{title}</h3>
    </div>
  );
}

/** Zendesk: upload an export. There is no token or OAuth connection. */
function ZendeskStart({
  onBack,
  onDone,
}: {
  onBack: () => void;
  onDone: (c: { id: string; label?: string | null }) => void;
}) {
  const [unavailable, setUnavailable] = useState(false);
  const [uploaded, setUploaded] = useState<Upload | null>(null);
  return (
    <Card className="max-w-xl space-y-4 p-5">
      <StepHeader
        title="Import from Zendesk"
        onBack={onBack}
        icon={<SourceIcon id="zendesk" className="size-8" />}
      />
      {unavailable && (
        <p role="note" className="text-xs text-muted-foreground">
          Uploading an export isn&apos;t available on this server.
        </p>
      )}
      <ZendeskExport
        upload={uploaded}
        onUploaded={setUploaded}
        onUnavailable={() => setUnavailable(true)}
        onContinue={(u) =>
          u.connection && onDone({ id: u.connection.id, label: u.connection.label })
        }
      />
    </Card>
  );
}

/** Intercom: connect with a token (can keep syncing) or upload an export (one-time). */
function IntercomStart({
  def,
  onBack,
  onDone,
}: {
  def: SourceDef;
  onBack: () => void;
  onDone: (c: { id: string; label?: string | null }, fromFiles: boolean) => void;
}) {
  const [mode, setMode] = useState<"token" | "export">("token");
  const [unavailable, setUnavailable] = useState(false);
  const [uploaded, setUploaded] = useState<Upload | null>(null);
  const active = unavailable ? "token" : mode;
  const tab = (id: "token" | "export", text: string) => (
    <button
      role="tab"
      aria-selected={active === id}
      disabled={id === "export" && unavailable}
      onClick={() => setMode(id)}
      className={cn(
        "rounded-lg border px-3 py-1.5 text-[13px] font-semibold disabled:opacity-50",
        active === id ? "border-primary bg-primary-soft text-primary-ink" : "border-border",
      )}
    >
      {text}
    </button>
  );
  return (
    <div className="space-y-4">
      <Card className="max-w-xl space-y-4 p-5">
        <StepHeader
          title="Import from Intercom"
          onBack={onBack}
          icon={<SourceIcon id="intercom" className="size-8" />}
        />
        <div
          role="tablist"
          aria-label="How to import from Intercom"
          className="flex flex-wrap gap-2"
        >
          {tab("token", "Connect with an Intercom access token")}
          {tab("export", "Upload an Intercom export")}
        </div>
        {active === "token" ? (
          <p className="text-xs text-muted-foreground">
            Brings conversations, contacts, companies, Help Center articles and macros, and can keep
            syncing new replies until go-live.
          </p>
        ) : (
          <p className="text-xs text-muted-foreground">
            One-time import: no sync. Brings conversations, notes and files, plus contacts,
            companies, teammates, teams, macros and articles if those files are in the upload.
          </p>
        )}
        {unavailable && (
          <p role="note" className="text-xs text-muted-foreground">
            Uploading an Intercom export isn&apos;t available on this server. Connect with an access
            token instead.
          </p>
        )}
        {active === "export" && (
          <IntercomExport
            upload={uploaded}
            onUploaded={setUploaded}
            onUnavailable={() => setUnavailable(true)}
            onContinue={(u) =>
              u.connection && onDone({ id: u.connection.id, label: u.connection.label }, true)
            }
          />
        )}
      </Card>
      {active === "token" && (
        <ConnectStep def={def} onBack={onBack} onDone={(c) => onDone(c, false)} />
      )}
    </div>
  );
}

/** Gorgias: upload exported files (the default) or connect with an API key. */
function GorgiasStart({
  def,
  onBack,
  onDone,
}: {
  def: SourceDef;
  onBack: () => void;
  onDone: (c: { id: string; label?: string | null }, fromFiles: boolean) => void;
}) {
  const [mode, setMode] = useState<"export" | "api">("export");
  const [unavailable, setUnavailable] = useState(false);
  const [uploaded, setUploaded] = useState<Upload | null>(null);
  const active = unavailable ? "api" : mode;
  const tab = (id: "export" | "api", text: string) => (
    <button
      role="tab"
      aria-selected={active === id}
      disabled={id === "export" && unavailable}
      onClick={() => setMode(id)}
      className={cn(
        "rounded-lg border px-3 py-1.5 text-[13px] font-semibold disabled:opacity-50",
        active === id ? "border-primary bg-primary-soft text-primary-ink" : "border-border",
      )}
    >
      {text}
    </button>
  );
  return (
    <div className="space-y-4">
      <Card className="max-w-xl space-y-4 p-5">
        <StepHeader
          title="Import from Gorgias"
          onBack={onBack}
          icon={<SourceIcon id="gorgias" className="size-8" />}
        />
        <div
          role="tablist"
          aria-label="How to import from Gorgias"
          className="flex flex-wrap gap-2"
        >
          {tab("export", "Upload exported files")}
          {tab("api", "Connect with an API key")}
        </div>
        {unavailable && (
          <p role="note" className="text-xs text-muted-foreground">
            Uploading Gorgias files isn&apos;t available on this server. Connect with an API key
            instead.
          </p>
        )}
        {active === "export" && (
          <GorgiasExport
            upload={uploaded}
            onUploaded={setUploaded}
            onUnavailable={() => setUnavailable(true)}
            onContinue={(u) =>
              u.connection && onDone({ id: u.connection.id, label: u.connection.label }, true)
            }
          />
        )}
      </Card>
      {active === "api" && (
        <ConnectStep def={def} onBack={onBack} onDone={(c) => onDone(c, false)} />
      )}
    </div>
  );
}

function ConnectStep({
  def,
  notice,
  pickOrg = false,
  onBack,
  onDone,
}: {
  def: SourceDef;
  /** The result of a sign-in the Admin just came back from. */
  notice?: string;
  pickOrg?: boolean;
  onBack: () => void;
  onDone: (c: { id: string; label?: string | null }) => void;
}) {
  const connect = useConnectImport();
  const signIn = useOAuthAvailable(def.id);
  const [showForm, setShowForm] = useState(false);
  const formVisible = !signIn || showForm;
  const [mode, setMode] = useState(def.authModes?.[0]?.id ?? "");
  const activeMode = def.authModes?.find((m) => m.id === mode);
  const credFields = activeMode?.credentials ?? def.credentials;
  const [error, setError] = useState<string | null>(null);
  const form = useFormik<{ settings: Record<string, string>; creds: Record<string, string> }>({
    initialValues: {
      settings: {
        ...Object.fromEntries(
          def.settings.filter((f) => f.options).map((f) => [f.key, f.options![0]!]),
        ),
        // Freshdesk imports archived tickets unless told otherwise.
        ...(def.id === "freshdesk" ? { include_archived: "true" } : {}),
      },
      creds: {},
    },
    // Every field that is not optional needs a value.
    validate: (v) => {
      const settingsErr: Record<string, string> = {};
      const credsErr: Record<string, string> = {};
      for (const f of def.settings)
        if (!f.optional && !v.settings[f.key]?.trim()) settingsErr[f.key] = `Enter ${f.label}`;
      for (const f of credFields)
        if (!f.optional && !v.creds[f.key]?.trim()) credsErr[f.key] = `Enter ${f.label}`;
      return {
        ...(Object.keys(settingsErr).length ? { settings: settingsErr } : {}),
        ...(Object.keys(credsErr).length ? { creds: credsErr } : {}),
      };
    },
    onSubmit: (v) => {
      setError(null);
      const clean = (o: Record<string, string>) =>
        Object.fromEntries(
          Object.entries(o)
            .filter(([, x]) => x.trim())
            .map(([k, x]) => [k, x.trim()]),
        );
      const sent = clean(v.settings);
      // Zoho: unchecked simply means the key is left out.
      if (def.id === "zoho" && sent.include_archived !== "true") delete sent.include_archived;
      connect.mutate(
        { source: def.id, settings: sent, credentials: clean(v.creds) },
        {
          onSuccess: (c) => {
            toast.success(`Connected to ${c.label ?? def.label}`);
            onDone(c);
          },
          onError: (e) => setError(e instanceof ApiError ? e.userMessage : "Couldn't connect."),
        },
      );
    },
  });
  const settings = form.values.settings;
  const creds = form.values.creds;
  const setSettings = (next: (s: Record<string, string>) => Record<string, string>) =>
    form.setFieldValue("settings", next(form.values.settings));
  const setCreds: React.Dispatch<React.SetStateAction<Record<string, string>>> = (next) =>
    form.setFieldValue("creds", typeof next === "function" ? next(form.values.creds) : next);
  const fieldErr = (group: "settings" | "creds", key: string) =>
    fieldError(form, `${group}.${key}`);

  return (
    <Card className="max-w-xl space-y-4 p-5">
      <StepHeader
        title={`Connect ${def.label}`}
        onBack={onBack}
        icon={<SourceIcon id={def.id} className="size-8" />}
      />
      {notice && (
        <p
          role="status"
          className="rounded-xl border border-border bg-surface-2 p-3 text-sm text-foreground-2"
        >
          {notice}
        </p>
      )}
      {signIn && (
        <OAuthConnect
          source={def.id}
          label={def.label}
          askOrg={pickOrg}
          askArchived={def.id === "zoho"}
        />
      )}
      {signIn && (
        <button
          type="button"
          onClick={() => setShowForm((v) => !v)}
          className="text-sm font-medium text-primary-ink hover:underline"
        >
          {showForm ? "Hide API credentials" : "Use API credentials instead"}
        </button>
      )}
      {formVisible && <p className="text-sm text-muted-foreground">{def.help}</p>}
      <form
        className={cn("space-y-3", !formVisible && "hidden")}
        noValidate
        autoComplete="off"
        onSubmit={form.handleSubmit}
      >
        {def.settings.map((f) => (
          <Field
            key={f.key}
            label={f.label}
            htmlFor={`imp-${f.key}`}
            hint={f.hint}
            error={fieldErr("settings", f.key)}
          >
            {f.options ? (
              <Select
                id={`imp-${f.key}`}
                value={settings[f.key] ?? f.options[0]}
                options={f.options.map((o) => ({ value: o, label: o.toUpperCase() }))}
                onChange={(e) => setSettings((s) => ({ ...s, [f.key]: e.target.value }))}
              />
            ) : (
              <Input
                id={`imp-${f.key}`}
                value={settings[f.key] ?? ""}
                onChange={(e) => setSettings((s) => ({ ...s, [f.key]: e.target.value }))}
              />
            )}
          </Field>
        ))}
        {def.authModes && (
          <fieldset>
            <legend className="text-[13px] font-medium text-foreground-2">How to connect</legend>
            <div className="mt-1.5 flex flex-wrap gap-3">
              {def.authModes.map((m) => (
                <label key={m.id} className="flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name="imp-auth-mode"
                    checked={mode === m.id}
                    onChange={() => {
                      setMode(m.id);
                      setCreds({});
                    }}
                  />
                  {m.label}
                </label>
              ))}
            </div>
            {activeMode?.help && (
              <p className="mt-1.5 text-xs text-muted-foreground">{activeMode.help}</p>
            )}
          </fieldset>
        )}
        <CredentialFields
          fields={credFields}
          creds={creds}
          setCreds={setCreds}
          errors={(k) => fieldErr("creds", k)}
        />
        {(def.id === "freshdesk" || def.id === "zoho") && (
          <div>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={settings.include_archived === "true"}
                onChange={(e) =>
                  setSettings((s) => ({
                    ...s,
                    // Freshdesk needs an explicit "false": a missing key means yes there.
                    include_archived: e.target.checked ? "true" : "false",
                  }))
                }
              />
              Include archived tickets
            </label>
            <p className="mt-1 text-xs text-muted-foreground">
              {def.id === "freshdesk"
                ? "Also import tickets Freshdesk archived (closed over 120 days ago). On by default. Slow on large accounts and uses your Freshdesk API quota."
                : "Also import archived tickets. Needs the Desk.search.READ scope. Zoho lists at most 5,000 archived tickets per department."}
            </p>
          </div>
        )}
        <p className="text-xs text-muted-foreground">
          Keys are stored encrypted and never shown again; only the last 4 characters are.
        </p>
        <FormError message={error ?? undefined} />
        <Button type="submit" loading={connect.isPending}>
          Connect
        </Button>
      </form>
    </Card>
  );
}

function CredentialFields({
  fields,
  creds,
  setCreds,
  errors,
}: {
  fields: FieldDef[];
  creds: Record<string, string>;
  setCreds: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  errors?: (key: string) => string | undefined;
}) {
  return (
    <>
      {fields.map((f) => (
        <Field key={f.key} label={f.label} htmlFor={`imp-${f.key}`} error={errors?.(f.key)}>
          <PasswordInput
            id={`imp-${f.key}`}
            autoComplete="off"
            value={creds[f.key] ?? ""}
            onChange={(e) => setCreds((s) => ({ ...s, [f.key]: e.target.value }))}
          />
        </Field>
      ))}
    </>
  );
}

function CsvStep({
  onBack,
  onDone,
}: {
  onBack: () => void;
  onDone: (c: { id: string; label?: string | null }) => void;
}) {
  const upload = useUploadImportCsv();
  const input = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);

  return (
    <Card className="max-w-xl space-y-4 p-5">
      <StepHeader title="Upload a CSV file" onBack={onBack} />
      <p className="text-sm text-muted-foreground">
        A UTF-8 CSV file up to 25 MB, with column names in the first row. If a required column is
        missing, we&apos;ll tell you which.
      </p>
      <input
        ref={input}
        type="file"
        accept=".csv,text/csv"
        aria-label="CSV file"
        className="block w-full text-sm file:mr-3 file:rounded-lg file:border file:border-border file:bg-surface-2 file:px-3 file:py-1.5 file:text-sm file:font-medium"
        onChange={() => setError(null)}
      />
      <FormError message={error ?? undefined} />
      <Button
        loading={upload.isPending}
        onClick={() => {
          const file = input.current?.files?.[0];
          if (!file) return setError("Choose a file first.");
          if (file.size > 25 * 1024 * 1024) return setError("That file is larger than 25 MB.");
          upload.mutate(file, {
            onSuccess: onDone,
            onError: (e) =>
              setError(
                e instanceof ApiError && e.status === 413
                  ? "That file is larger than 25 MB."
                  : e instanceof ApiError
                    ? e.userMessage
                    : "Upload failed.",
              ),
          });
        }}
      >
        <FileUp className="size-4" /> Upload
      </Button>
    </Card>
  );
}

function PlanStep({
  connectionId,
  source,
  account,
  fromFiles = false,
  onBack,
  onStarted,
}: {
  connectionId: string;
  source: string;
  account: string | null;
  /** An upload connection: it never syncs. */
  fromFiles?: boolean;
  onBack: () => void;
  onStarted: (runId: string) => void;
}) {
  const discover = useDiscoverImport(connectionId);
  const teams = useTeams();
  const dry = useDryRunImport(connectionId);
  const start = useStartImport(connectionId);
  const [kinds, setKinds] = useState<ImportKind[]>(KINDS.map((k) => k.id));
  const [teamMap, setTeamMap] = useState<Record<string, string | null> | null>(null);
  const [tagMap, setTagMap] = useState<SourceMap>({});
  const [fieldMap, setFieldMap] = useState<SourceMap>({});
  const [sync, setSync] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [statusMap, setStatusMap] = useState<Record<string, StatusTarget>>({});
  const [answers, setAnswers] = useState<Record<string, FieldChoice>>({});
  const conn = useImportConnection(source === "freshdesk" ? connectionId : null);

  if (discover.isPending) return <Skeleton className="h-48" />;
  if (discover.isError)
    return (
      <>
        <StepHeader title="Look at the source" onBack={onBack} />
        <LoadError error={discover.error} />
      </>
    );
  const d = discover.data;
  const statuses = d.statuses ?? [];
  const fields = dry.data?.fields ?? [];
  const map = teamMap ?? Object.fromEntries(d.groups.map((g) => [g.id, g.suggested_team_id]));
  const opts = {
    kinds,
    team_map: map,
    ...(cleanMap(tagMap) ? { tag_map: cleanMap(tagMap) } : {}),
    ...(cleanMap(fieldMap) ? { field_map: cleanMap(fieldMap) } : {}),
    ...(statuses.length ? { status_map: statusMap } : {}),
    ...(fields.length ? { field_plan: planWithDefaults(fields, answers) } : {}),
  };
  const unmapped = statuses.filter((x) => !statusMap[x.code]).length;
  const open = openDecisions(fields, answers);
  // Fields only appear after a dry run, so for these sources it comes before "Start import".
  const needsDry =
    (source === "zendesk" || source === "freshdesk" || source === "intercom") && !dry.data;
  const blocked = unmapped > 0 || open > 0 || needsDry;
  const teamOptions = [
    { value: "", label: "No team" },
    ...(teams.data ?? []).map((t) => ({ value: t.id, label: t.name })),
  ];

  return (
    <div className="space-y-4">
      <StepHeader title={`Import from ${account ?? label(source)}`} onBack={onBack} />
      {source === "freshdesk" && conn.data && <FreshdeskKeyInfo c={conn.data} />}
      {source === "intercom" && (
        <ImportRules connectionId={null} sourceLabel="Intercom" allowFile fileSource="intercom" />
      )}
      {(source === "zendesk" || source === "freshdesk") && (
        <ImportRules
          connectionId={connectionId}
          sourceLabel={label(source)}
          allowFile={source === "zendesk"}
        />
      )}
      <Card className="space-y-4 p-5">
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-5">
          {Object.entries(d.counts).map(([k, n]) => (
            <div key={k} className="rounded-lg bg-surface-2 p-3">
              <dt className="text-xs text-muted-foreground capitalize">{k.replace(/_/g, " ")}</dt>
              <dd className="text-lg font-semibold tabular-nums">{n.toLocaleString()}</dd>
            </div>
          ))}
        </dl>
        <Warnings items={d.warnings} />

        <fieldset>
          <legend className="text-[13px] font-medium text-foreground-2">What to import</legend>
          <div className="mt-1.5 flex flex-wrap gap-3">
            {KINDS.map((k) => (
              <label key={k.id} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={kinds.includes(k.id)}
                  onChange={(e) =>
                    setKinds(e.target.checked ? [...kinds, k.id] : kinds.filter((x) => x !== k.id))
                  }
                />
                {k.label}
              </label>
            ))}
          </div>
        </fieldset>

        {d.groups.length > 0 && (
          <div>
            <h4 className="text-[13px] font-medium text-foreground-2">
              Which team gets each group
            </h4>
            <ul className="mt-2 divide-y divide-border rounded-lg border border-border">
              {d.groups.map((g) => (
                <li key={g.id} className="flex flex-wrap items-center gap-3 px-3 py-2">
                  <span className="min-w-0 flex-1 truncate text-sm">{g.name}</span>
                  <div className="w-52">
                    <Select
                      aria-label={`Team for ${g.name}`}
                      value={map[g.id] ?? ""}
                      options={teamOptions}
                      onChange={(e) => setTeamMap({ ...map, [g.id]: e.target.value || null })}
                    />
                  </div>
                </li>
              ))}
            </ul>
          </div>
        )}

        <ImportMapping
          connectionId={connectionId}
          discovery={d}
          tagMap={tagMap}
          fieldMap={fieldMap}
          onTagMap={setTagMap}
          onFieldMap={setFieldMap}
          onGroups={(g) => setTeamMap({ ...map, ...g })}
        />

        {statuses.length > 0 && (
          <div>
            <h4 className="text-[13px] font-medium text-foreground-2">
              What each custom status becomes
            </h4>
            <ul className="mt-2 divide-y divide-border rounded-lg border border-border">
              {statuses.map((x) => (
                <li key={x.code} className="flex flex-wrap items-center gap-3 px-3 py-2">
                  <span className="min-w-0 flex-1 truncate text-sm">{x.label}</span>
                  <div className="w-44">
                    <Select
                      aria-label={`Status for ${x.label}`}
                      value={statusMap[x.code] ?? ""}
                      options={[
                        { value: "", label: "Choose…" },
                        { value: "open", label: "Open" },
                        { value: "pending", label: "Pending" },
                        { value: "resolved", label: "Resolved" },
                      ]}
                      onChange={(e) => {
                        const next = { ...statusMap };
                        if (e.target.value) next[x.code] = e.target.value as StatusTarget;
                        else delete next[x.code];
                        setStatusMap(next);
                      }}
                    />
                  </div>
                </li>
              ))}
            </ul>
            {unmapped > 0 && (
              <p className="mt-1 text-xs text-warning">
                {unmapped} status{unmapped === 1 ? "" : "es"} still to map.
              </p>
            )}
          </div>
        )}

        {d.status_map.length > 0 && (
          <p className="text-xs text-muted-foreground">
            Statuses: {d.status_map.map((s) => `${s.from} → ${s.to}`).join(", ")}
          </p>
        )}
      </Card>

      {dry.data && (
        <Card className="space-y-2 p-5" aria-live="polite">
          <h4 className="text-sm font-semibold">Dry run: nothing was saved</h4>
          <ul className="grid gap-1 text-sm sm:grid-cols-2">
            {Object.entries(dry.data.will_create).map(([k, n]) => (
              <li key={k} className="capitalize">
                {k}: <strong>{n.toLocaleString()}</strong> to create
                {dry.data.already_imported[k]
                  ? `, ${dry.data.already_imported[k]!.toLocaleString()} already imported`
                  : ""}
              </li>
            ))}
          </ul>
          <Warnings items={dry.data.warnings} />
        </Card>
      )}

      <ImportFieldPlan fields={fields} answers={answers} onChange={setAnswers} />

      {!fromFiles && (
        <Card className="flex items-center justify-between gap-4 p-4">
          <div>
            <p id="imp-sync" className="text-sm font-medium">
              Keep syncing until we go live
            </p>
            <p id="imp-sync-d" className="text-xs text-muted-foreground">
              Looks for new and changed tickets every 5 minutes. The stored key is kept until you
              stop.
            </p>
          </div>
          <Switch
            checked={sync}
            onChange={setSync}
            labelledBy="imp-sync"
            describedBy="imp-sync-d"
          />
        </Card>
      )}

      <FormError message={error ?? undefined} />
      {checking && (
        <PreMigrationDialog connectionId={connectionId} onClose={() => setChecking(false)} />
      )}
      <div className="flex flex-wrap justify-end gap-3">
        {source !== "csv" && (
          <Button variant="outline" onClick={() => setChecking(true)}>
            <ClipboardList className="size-4" /> Check before import
          </Button>
        )}
        <Button
          variant="outline"
          disabled={kinds.length === 0}
          loading={dry.isPending}
          onClick={() => {
            setError(null);
            dry.mutate(opts, {
              onError: (e) => setError(e instanceof ApiError ? e.userMessage : "Dry run failed."),
            });
          }}
        >
          Dry run
        </Button>
        <Button
          disabled={kinds.length === 0 || blocked}
          title={
            needsDry
              ? "Run a dry run first, to see what happens to your fields."
              : blocked
                ? "Finish the choices above first."
                : undefined
          }
          loading={start.isPending}
          onClick={() => {
            setError(null);
            start.mutate(fromFiles ? opts : { ...opts, sync }, {
              onSuccess: (r) => onStarted(r.id),
              onError: (e) =>
                setError(e instanceof ApiError ? e.userMessage : "Couldn't start the import."),
            });
          }}
        >
          Start import
        </Button>
      </div>
    </div>
  );
}

function Warnings({ items }: { items: string[] }) {
  if (items.length === 0) return null;
  return (
    <ul
      role="note"
      className="space-y-1 rounded-lg border border-warning/30 bg-warning-soft px-3 py-2 text-xs text-warning"
    >
      {items.map((w) => (
        <li key={w} className="flex gap-2">
          <AlertTriangle className="mt-0.5 size-3.5 flex-none" aria-hidden />
          {w}
        </li>
      ))}
    </ul>
  );
}

const num = (v: unknown) => (typeof v === "number" ? v : 0);

export function CountsList({ run }: { run: ImportRun }) {
  const rows = Object.entries(run.counts).filter(([k]) => k !== "sync");
  if (rows.length === 0) return null;
  return (
    <ul className="grid gap-1 text-sm sm:grid-cols-2">
      {rows.map(([k, v]) => (
        <li key={k} className="capitalize">
          {k.replace(/_/g, " ")}:{" "}
          {typeof v === "number" ? (
            <strong>{v.toLocaleString()}</strong>
          ) : (
            Object.entries(v)
              .map(([n, c]) => `${c.toLocaleString()} ${n.replace(/_/g, " ")}`)
              .join(" · ")
          )}
        </li>
      ))}
    </ul>
  );
}

function RunStep({
  runId,
  connectionId,
  fromFiles = false,
  onAgain,
  onHistory,
}: {
  runId: string;
  connectionId: string | null;
  fromFiles?: boolean;
  onAgain: () => void;
  onHistory: () => void;
}) {
  const q = useImportRun(runId);
  const [goLive, setGoLive] = useState(false);
  const syncNow = useSyncNow(runId);
  const syncStop = useSyncStop(runId);
  const { ask, dialog } = useConfirm();
  const resume = useResumeImport(runId);
  const close = useCloseImportConnection(connectionId ?? "");
  const [closed, setClosed] = useState(false);
  const [stoppedLive, setStoppedLive] = useState(false);
  const [showFailures, setShowFailures] = useState(false);
  const [resumeError, setResumeError] = useState<string | null>(null);

  if (q.isPending) return <Skeleton className="h-40" />;
  if (q.isError) return <LoadError error={q.error} />;
  const r = q.data;
  const busy = r.state === "queued" || r.state === "running";
  const sync = r.counts.sync;

  return (
    <Card className="space-y-4 p-5" aria-live="polite">
      {dialog}
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-base font-semibold">Import from {r.label ?? label(r.source)}</h3>
        <RunBadge run={r} />
        <VerifiedBadge run={r} />
      </div>
      {busy && (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin" aria-hidden /> Importing… this page updates by
          itself.
          {!!r.retry_attempts && r.retry_attempts > 0
            ? ` The source had a temporary error; retrying (try ${r.retry_attempts})…`
            : ""}
        </p>
      )}
      <CountsList run={r} />
      {r.state === "done" && r.source === "gorgias" && fromFiles && (
        <p role="note" className="text-xs text-muted-foreground">
          Files are one-time and never a full history. Tickets already in CeDesk are reused, not
          copied: only new messages are added, each with a system line saying so. Help Center
          articles arrive as <strong>drafts</strong>: review and publish them in the Help Center.
        </p>
      )}
      {connectionId && r.source !== "csv" && !fromFiles && (
        <ImportCredentialStatus
          connectionId={connectionId}
          syncOn={r.sync_on}
          running={busy}
          failed={r.state === "failed"}
          runError={resumeError ?? r.last_error}
        />
      )}

      {r.state === "done" && r.report && (
        <RunReport report={r.report} onShowFailures={() => setShowFailures(true)} />
      )}
      {showFailures && <FailuresList runId={runId} />}

      {r.state === "failed" && (
        <>
          <FormError message={resumeError ?? r.last_error ?? "The import failed."} />
          <p className="text-xs text-muted-foreground">
            <strong>Resume</strong> carries on where it stopped. <strong>Start again</strong> reads
            everything again (what is already imported is skipped).
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              loading={resume.isPending}
              onClick={() => {
                setResumeError(null);
                resume.mutate(undefined, {
                  onError: (e) =>
                    setResumeError(e instanceof ApiError ? conflictMessage(e) : "Couldn't resume."),
                });
              }}
            >
              Resume
            </Button>
            <Button variant="outline" onClick={onAgain}>
              Start again
            </Button>
          </div>
          {connectionId && r.source !== "csv" && !fromFiles && credentialFields(r.source) && (
            <UpdateCredentials
              connectionId={connectionId}
              fields={credentialFields(r.source)!}
              modes={SOURCES.find((x) => x.id === r.source)?.authModes}
              onUpdated={() => setResumeError(null)}
            />
          )}
        </>
      )}

      {r.state === "done" && r.sync_on && (
        <div className="space-y-3 rounded-xl bg-surface-2 p-4">
          <p className="text-sm">
            Syncing every 5 minutes
            {r.last_sync_at ? ` · last look ${formatDateTime(r.last_sync_at)}` : ""}
          </p>
          {typeof sync === "object" && (
            <p className="text-sm text-muted-foreground">
              {num(sync.created)} created · {num(sync.updated)} updated · {num(sync.new_messages)}{" "}
              new messages
            </p>
          )}
          {r.last_error && (
            <Warnings items={[`${r.last_error} The sync keeps trying every hour.`]} />
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              loading={syncNow.isPending}
              onClick={() =>
                syncNow.mutate(undefined, {
                  onSuccess: () => toast.success("Sync started"),
                  onError: (e) =>
                    toast.error(e instanceof ApiError ? e.userMessage : "Couldn't sync"),
                })
              }
            >
              <RefreshCw className="size-4" /> Sync now
            </Button>
            <Button
              variant="outline"
              loading={syncStop.isPending}
              onClick={() =>
                ask({
                  title: "Stop syncing?",
                  message: "We're live: syncing stops and the stored key is deleted.",
                  confirmLabel: "Stop syncing",
                  tone: "warning",
                  run: () =>
                    syncStop.mutate(undefined, {
                      onSuccess: () => {
                        setStoppedLive(true);
                        toast.success("Syncing stopped");
                      },
                      onError: (e) =>
                        toast.error(e instanceof ApiError ? e.userMessage : "Couldn't stop"),
                    }),
                })
              }
            >
              We&apos;re live: stop syncing
            </Button>
          </div>
        </div>
      )}

      {r.state === "done" &&
        !r.sync_on &&
        connectionId &&
        !fromFiles &&
        !closed &&
        !stoppedLive && (
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-sm text-muted-foreground">
              Finished. You can delete the stored key now.
            </p>
            <Button
              variant="outline"
              size="sm"
              loading={close.isPending}
              onClick={() =>
                close.mutate(undefined, {
                  onSuccess: () => {
                    setClosed(true);
                    toast.success("Stored key deleted");
                  },
                  onError: (e) =>
                    toast.error(e instanceof ApiError ? e.userMessage : "Couldn't close"),
                })
              }
            >
              Delete stored key
            </Button>
          </div>
        )}
      {(closed || stoppedLive) && (
        <p className="text-sm text-success">
          {stoppedLive
            ? "Syncing stopped. The stored key is already deleted."
            : "Stored key deleted."}
        </p>
      )}

      {goLive && <CutoverDialog runId={runId} onClose={() => setGoLive(false)} />}
      {!busy && (
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={() => setGoLive(true)}>
            <ClipboardList className="size-4" /> Go-live checklist
          </Button>
          <Button variant="ghost" size="sm" onClick={onAgain}>
            New import
          </Button>
          <Button variant="ghost" size="sm" onClick={onHistory}>
            See history
          </Button>
        </div>
      )}
    </Card>
  );
}

/** Fields to re-enter on "Update credentials" (Zendesk also gets a mode choice via `authModes`). */
function credentialFields(source: string): FieldDef[] | null {
  const def = SOURCES.find((s) => s.id === source);
  if (!def) return null;
  const fields = def.authModes?.[0]?.credentials ?? def.credentials;
  return fields.length ? fields : null;
}

function RunBadge({ run }: { run: ImportRun }) {
  if (run.state === "failed") return <Badge tone="danger">Failed</Badge>;
  if (run.state === "done") {
    const exceptions = run.outcome === "complete_with_exceptions";
    if (run.sync_on) return <Badge tone={exceptions ? "warning" : "info"}>Syncing</Badge>;
    return exceptions ? (
      <Badge tone="warning">
        <AlertTriangle className="size-3" /> Complete, with exceptions
      </Badge>
    ) : (
      <Badge tone="success">
        <CheckCircle2 className="size-3" /> Complete
      </Badge>
    );
  }
  return <Badge tone="primary">Running</Badge>;
}

function VerifiedBadge({ run }: { run: ImportRun }) {
  if (!run.signed_off_at) return null;
  const who = run.signed_off_by ?? "Unknown";
  return (
    <Badge tone="success" title={`Verified by ${who} on ${formatDateTime(run.signed_off_at)}`}>
      Verified
    </Badge>
  );
}

const pretty = (k: string) => k.replace(/_/g, " ");

/** One panel per imported kind: the headline number (created) and the rest as small chips. */
function KindStats({ run }: { run: ImportRun }) {
  const rows = Object.entries(run.counts).filter(([k]) => k !== "sync");
  if (rows.length === 0) {
    return <p className="text-sm text-muted-foreground">Nothing imported yet.</p>;
  }
  return (
    <div className="grid gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
      {rows.map(([k, v]) => {
        const detail = typeof v === "number" ? { total: v } : v;
        const head = typeof v === "number" ? v : (v.created ?? 0);
        const rest = Object.entries(detail).filter(
          ([n]) => typeof v === "number" || n !== "created",
        );
        return (
          <div key={k} className="rounded-xl border border-border bg-surface-2/60 p-3">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
                {pretty(k)}
              </span>
              <span className="text-xl font-semibold tabular-nums">{head.toLocaleString()}</span>
            </div>
            {typeof v !== "number" && <p className="text-[11px] text-muted-foreground">created</p>}
            {typeof v !== "number" && rest.length > 0 && (
              <ul className="mt-2 flex flex-wrap gap-1">
                {rest.map(([n, c]) => (
                  <li
                    key={n}
                    className={cn(
                      "rounded-md bg-surface px-1.5 py-0.5 text-[11px] ring-1 ring-border",
                      c === 0 ? "text-muted-foreground/70" : "text-foreground-2",
                    )}
                  >
                    <span className="capitalize">{pretty(n)}</span>{" "}
                    <strong className="font-semibold tabular-nums">{c.toLocaleString()}</strong>
                  </li>
                ))}
              </ul>
            )}
          </div>
        );
      })}
    </div>
  );
}

function duration(a?: string | null, b?: string | null) {
  if (!a || !b) return null;
  const sec = Math.max(0, Math.round((new Date(b).getTime() - new Date(a).getTime()) / 1000));
  if (Number.isNaN(sec)) return null;
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  return m < 60 ? `${m}m ${sec % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
}

function Meta({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
        {label}
      </dt>
      <dd className="mt-0.5 truncate text-[13px] font-medium">{children}</dd>
    </div>
  );
}

/** Sync now / stop syncing for a live run, straight from its History card. */
function HistorySyncActions({ run }: { run: ImportRun }) {
  const syncNow = useSyncNow(run.id);
  const syncStop = useSyncStop(run.id);
  const { ask, dialog } = useConfirm();
  return (
    <div className="flex flex-wrap gap-2">
      {dialog}
      <Button
        variant="outline"
        size="sm"
        loading={syncNow.isPending}
        onClick={() =>
          syncNow.mutate(undefined, {
            onSuccess: () => toast.success("Sync started"),
            onError: (e) => toast.error(e instanceof ApiError ? e.userMessage : "Couldn't sync"),
          })
        }
      >
        <RefreshCw className="size-4" /> Sync now
      </Button>
      <Button
        variant="outline"
        size="sm"
        loading={syncStop.isPending}
        onClick={() =>
          ask({
            title: "Stop syncing?",
            message: "We're live: syncing stops and the stored key is deleted.",
            confirmLabel: "Stop syncing",
            tone: "warning",
            run: () =>
              syncStop.mutate(undefined, {
                onSuccess: () => toast.success("Syncing stopped"),
                onError: (e) =>
                  toast.error(e instanceof ApiError ? e.userMessage : "Couldn't stop"),
              }),
          })
        }
      >
        We&apos;re live: stop syncing
      </Button>
    </div>
  );
}

function GoLiveButton({ runId }: { runId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        <ClipboardList className="size-4" /> Go-live checklist
      </Button>
      {open && <CutoverDialog runId={runId} onClose={() => setOpen(false)} />}
    </div>
  );
}

function History() {
  const q = useImportHistory();
  if (q.isPending) {
    return (
      <div className="space-y-3">
        <Skeleton className="h-40" />
        <Skeleton className="h-40" />
      </div>
    );
  }
  if (q.isError) return <LoadError error={q.error} />;
  if (q.data.length === 0) {
    return (
      <Card>
        <EmptyState icon={<FileUp className="size-6" />} title="No imports yet">
          Imports you run will show up here.
        </EmptyState>
      </Card>
    );
  }
  return (
    <ul className="space-y-3">
      {q.data.map((r) => {
        const took = duration(r.started_at, r.finished_at);
        return (
          <li key={r.id}>
            <Card className="space-y-4 p-4 sm:p-5">
              <div className="flex flex-wrap items-center gap-3">
                <SourceIcon id={r.source} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-[15px] font-semibold">{label(r.source)}</h3>
                    <RunBadge run={r} />
                    <VerifiedBadge run={r} />
                  </div>
                  {r.label && <p className="truncate text-xs text-muted-foreground">{r.label}</p>}
                </div>
                {r.kinds.length > 0 && (
                  <ul className="flex flex-wrap gap-1">
                    {r.kinds.map((k) => (
                      <li
                        key={k}
                        className="rounded-full bg-primary-soft px-2 py-0.5 text-[11px] font-medium text-primary capitalize"
                      >
                        {k}
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <dl className="grid grid-cols-2 gap-x-4 gap-y-3 border-y border-border py-3 sm:grid-cols-4">
                <Meta label="Started by">{r.started_by ?? "—"}</Meta>
                <Meta label="Started">{r.started_at ? formatDateTime(r.started_at) : "—"}</Meta>
                <Meta label="Finished">{r.finished_at ? formatDateTime(r.finished_at) : "—"}</Meta>
                <Meta label="Duration">{took ?? "—"}</Meta>
              </dl>

              <KindStats run={r} />

              {r.connection_id && r.source !== "csv" && (
                <ImportCredentialStatus
                  connectionId={r.connection_id}
                  syncOn={r.sync_on}
                  running={r.state === "running" || r.state === "queued"}
                  failed={r.state === "failed"}
                  runError={r.last_error}
                />
              )}

              {r.sync_on && r.source !== "csv" && <HistorySyncActions run={r} />}

              <GoLiveButton runId={r.id} />

              {r.last_error && (
                <p
                  role="alert"
                  className="flex gap-2 rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger"
                >
                  <AlertTriangle className="mt-0.5 size-3.5 flex-none" aria-hidden />
                  {r.last_error}
                </p>
              )}
            </Card>
          </li>
        );
      })}
    </ul>
  );
}
