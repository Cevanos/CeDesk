"use client";

import { CheckCircle2, KeyRound, XCircle } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { useConfirm } from "@/components/ui/confirm";
import { Badge, Button, Card, Field, Input, Select, Skeleton } from "@/components/ui/primitives";
import { useCanManageAi } from "@/hooks/ai/feature";
import {
  useRemoveTriageProvider,
  useSaveTriageProvider,
  useTestTriageProvider,
  useTriageProvider,
  useTriageProviderModels,
} from "@/hooks/ai/triage";
import {
  DAILY_LIMIT_MAX,
  DAILY_LIMIT_MIN,
  KEY_HINT,
  draftFrom,
  emptyDraft,
  isBedrock,
  keyRequired,
  maskedHint,
  modelsOf,
  providerBody,
  providersOf,
  shortTime,
  usageText,
  type ProviderDraft,
} from "@/lib/ai-provider";
import { ApiError } from "@/lib/api/client";
import type { AiProviderConfig, AiProviderModel } from "@/lib/api/triage-types";

const n = (v: number) => v.toLocaleString("en-US");

/** The sentence for a failed request. The key is never part of it. */
function providerError(e: unknown, fallback: string): string {
  if (e instanceof ApiError) {
    if (e.status === 503) return "The provider can't be reached right now. Try again.";
    if (e.status === 403) return "You need the Manage AI right to change this.";
    if (e.message && e.status !== 500) return e.message;
  }
  return fallback;
}

/**
 * Settings → AI → Triage: "AI provider". Lets a workspace run AI Triage on its own AI key.
 * Shown only when GET /ai/triage/provider answers 200: hidden for 403 (no Manage AI) and 404
 * (own keys are off on this server).
 */
export function TriageProviderCard() {
  const manage = useCanManageAi();
  const q = useTriageProvider(manage);
  const [editing, setEditing] = useState(false);

  if (!manage) return null;
  if (q.isPending) return <Skeleton className="h-40" />;
  if (q.isError) {
    if (q.error instanceof ApiError && [403, 404].includes(q.error.status)) return null;
    return (
      <Card className="p-5">
        <h3 className="text-sm font-semibold">AI provider</h3>
        <p role="alert" className="mt-1 text-sm text-danger">
          {providerError(q.error, "The AI provider settings could not be loaded.")}
        </p>
      </Card>
    );
  }

  const c = q.data;
  return (
    <Card className="p-5" aria-label="AI provider">
      {c.configured && !editing ? (
        <ProviderSummary c={c} onChange={() => setEditing(true)} />
      ) : (
        <ProviderForm
          saved={c.configured ? c : undefined}
          onDone={() => setEditing(false)}
          onCancel={c.configured ? () => setEditing(false) : undefined}
        />
      )}
      {c.cevanos_connected && (
        <p className="mt-3 text-xs text-muted-foreground">
          Cevanos is connected, so AI Triage uses Cevanos. This key is used only if Cevanos is
          disconnected.
        </p>
      )}
    </Card>
  );
}

/* ---------- saved ---------- */

function TestStatus({ c }: { c: AiProviderConfig }) {
  if (c.test_ok === true) {
    return (
      <Badge tone="success">
        <CheckCircle2 className="size-3" aria-hidden />
        Connection works
      </Badge>
    );
  }
  if (c.test_ok === false) {
    return (
      <Badge tone="danger">
        <XCircle className="size-3" aria-hidden />
        Connection failed
      </Badge>
    );
  }
  return <Badge tone="warning">Not tested yet</Badge>;
}

function ProviderSummary({ c, onChange }: { c: AiProviderConfig; onChange: () => void }) {
  const test = useTestTriageProvider();
  const remove = useRemoveTriageProvider();
  const { ask, dialog } = useConfirm();
  const [testErr, setTestErr] = useState<string | null>(null);

  const runTest = () => {
    setTestErr(null);
    test.mutate(undefined, {
      onError: (e) => setTestErr(providerError(e, "The test could not run. Try again.")),
    });
  };

  const askRemove = () =>
    ask({
      title: "Remove the AI key?",
      message: "AI Triage will stop until you add a key again or connect Cevanos.",
      confirmLabel: "Remove",
      tone: "danger",
      run: () =>
        remove.mutateAsync(undefined).then(
          () => toast.success("AI key removed"),
          (e) => toast.error(providerError(e, "The key could not be removed. Try again.")),
        ),
    });

  const parts = [
    c.provider_name ?? c.provider,
    c.model_name ?? c.model,
    c.key_hint ? `key ${maskedHint(c.key_hint)}` : null,
    c.region,
    `up to ${n(c.daily_limit)} runs a day`,
  ].filter(Boolean);

  return (
    <div>
      {dialog}
      <div className="flex flex-wrap items-center gap-2">
        <KeyRound className="size-4 text-muted-foreground" aria-hidden />
        <h3 className="text-sm font-semibold">AI provider</h3>
        <span className="ml-auto">
          <TestStatus c={c} />
        </span>
      </div>
      <p className="mt-1 text-sm">{parts.join(" · ")}</p>
      {c.updated_by_name || c.updated_at ? (
        <p className="text-xs text-muted-foreground">
          Changed{c.updated_by_name ? ` by ${c.updated_by_name}` : ""}
          {c.updated_at ? `, ${shortTime(c.updated_at)}` : ""}
        </p>
      ) : null}

      {!c.readable && (
        <p
          role="alert"
          className="mt-3 rounded-lg border border-warning/30 bg-warning-soft px-3 py-2 text-sm text-warning"
        >
          The saved key can&apos;t be read anymore (server key changed). Enter it again.
        </p>
      )}
      {c.readable && c.model && !c.model_name && (
        <p
          role="alert"
          className="mt-3 rounded-lg border border-warning/30 bg-warning-soft px-3 py-2 text-sm text-warning"
        >
          This model is no longer offered. Pick another model.
        </p>
      )}

      {c.test_ok === true && c.tested_at && (
        <p className="mt-2 text-xs text-success">Tested {shortTime(c.tested_at)}</p>
      )}
      {c.test_ok === false && c.test_message && (
        <p role="alert" className="mt-2 text-sm text-danger">
          {c.test_message}
        </p>
      )}
      {testErr && (
        <p role="alert" className="mt-2 text-sm text-danger">
          {testErr}
        </p>
      )}

      <dl className="mt-3 grid gap-2 sm:grid-cols-2">
        <div className="rounded-lg bg-surface-2 px-3 py-2">
          <dt className="text-[11px] text-muted-foreground">Today (UTC)</dt>
          <dd className="text-sm tabular-nums">{usageText(c.usage_today)}</dd>
        </div>
        <div className="rounded-lg bg-surface-2 px-3 py-2">
          <dt className="text-[11px] text-muted-foreground">Last 30 days</dt>
          <dd className="text-sm tabular-nums">{usageText(c.usage_30_days)}</dd>
        </div>
      </dl>
      <p className="mt-1 text-xs text-muted-foreground">
        Tokens as your provider reported them. Your provider charges for these.
      </p>

      <div className="mt-3 flex flex-wrap gap-2">
        <Button
          variant={c.test_ok === null ? "primary" : "outline"}
          loading={test.isPending}
          onClick={runTest}
        >
          {test.isPending ? "Testing…" : "Test connection"}
        </Button>
        <Button variant="outline" onClick={onChange}>
          Change
        </Button>
        <Button variant="ghost" className="text-danger" onClick={askRemove}>
          Remove
        </Button>
      </div>
    </div>
  );
}

/* ---------- form ---------- */

function ProviderForm({
  saved,
  onDone,
  onCancel,
}: {
  saved: AiProviderConfig | undefined;
  onDone: () => void;
  onCancel?: () => void;
}) {
  const models = useTriageProviderModels();
  const save = useSaveTriageProvider();
  const [d, setD] = useState<ProviderDraft>(() => (saved ? draftFrom(saved) : emptyDraft()));
  const [err, setErr] = useState<string | null>(null);
  const set = <K extends keyof ProviderDraft>(k: K, v: ProviderDraft[K]) =>
    setD((s) => ({ ...s, [k]: v }));

  const list: AiProviderModel[] = models.data ?? [];
  const bedrock = isBedrock(d.provider);
  const needKey = d.provider ? keyRequired(saved, d.provider) : true;
  const keepHint =
    !needKey && saved?.key_hint ? `Leave empty to keep ${maskedHint(saved.key_hint)}` : undefined;

  const pickProvider = (p: string) =>
    setD((s) =>
      s.provider === p
        ? s
        : { ...s, provider: p, model: "", apiKey: "", accessKeyId: "", secretAccessKey: "" },
    );

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const r = providerBody(d, saved);
    if ("error" in r) return setErr(r.error);
    setErr(null);
    save.mutate(r.body, {
      onSuccess: () => {
        // Don't keep the key in memory after Save.
        setD((s) => ({ ...s, apiKey: "", accessKeyId: "", secretAccessKey: "" }));
        toast.success("AI provider saved. Test the connection next.");
        onDone();
      },
      onError: (x) => setErr(providerError(x, "The AI provider could not be saved. Try again.")),
    });
  };

  return (
    <form noValidate onSubmit={submit} className="space-y-4">
      <div>
        <div className="flex items-center gap-2">
          <KeyRound className="size-4 text-muted-foreground" aria-hidden />
          <h3 className="text-sm font-semibold">AI provider</h3>
        </div>
        <p className="text-xs text-muted-foreground">
          Use your own AI account for AI Triage. Your key is stored encrypted and never shown again.
        </p>
      </div>

      {models.isError && (
        <p role="alert" className="text-sm text-danger">
          {providerError(models.error, "The list of models could not be loaded.")}
        </p>
      )}

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Provider" htmlFor="ai-provider">
          <Select
            id="ai-provider"
            placeholder="Choose…"
            searchable={false}
            disabled={models.isPending}
            value={d.provider}
            options={providersOf(list)}
            onChange={(e) => pickProvider(e.target.value)}
          />
        </Field>
        <Field label="Model" htmlFor="ai-model">
          <Select
            id="ai-model"
            placeholder="Choose…"
            disabled={!d.provider}
            value={d.model}
            options={modelsOf(list, d.provider)}
            onChange={(e) => set("model", e.target.value)}
          />
        </Field>

        {bedrock && (
          <Field label="Region" htmlFor="ai-region" hint="The AWS region, for example us-east-1.">
            <Input
              id="ai-region"
              autoComplete="off"
              placeholder="us-east-1"
              value={d.region}
              onChange={(e) => set("region", e.target.value)}
            />
          </Field>
        )}

        {d.provider && !bedrock && (
          <Field
            label="API key"
            htmlFor="ai-api-key"
            hint={KEY_HINT[d.provider]}
            className="sm:col-span-2"
          >
            <Input
              id="ai-api-key"
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder={keepHint ?? "Paste the key"}
              value={d.apiKey}
              onChange={(e) => set("apiKey", e.target.value)}
            />
          </Field>
        )}

        {bedrock && (
          <>
            <Field label="Access key ID" htmlFor="ai-access-key-id">
              <Input
                id="ai-access-key-id"
                type="password"
                autoComplete="off"
                spellCheck={false}
                placeholder={keepHint ?? "AKIA…"}
                value={d.accessKeyId}
                onChange={(e) => set("accessKeyId", e.target.value)}
              />
            </Field>
            <Field label="Secret access key" htmlFor="ai-secret-access-key">
              <Input
                id="ai-secret-access-key"
                type="password"
                autoComplete="off"
                spellCheck={false}
                placeholder={keepHint ? "Leave empty to keep the saved key" : ""}
                value={d.secretAccessKey}
                onChange={(e) => set("secretAccessKey", e.target.value)}
              />
            </Field>
            <p className="text-xs text-muted-foreground sm:col-span-2">{KEY_HINT.bedrock}</p>
          </>
        )}

        <Field
          label="Daily limit"
          htmlFor="ai-daily-limit"
          hint={`Runs a day (${DAILY_LIMIT_MIN} to ${n(DAILY_LIMIT_MAX)}), counted per UTC day.`}
        >
          <Input
            id="ai-daily-limit"
            type="number"
            inputMode="numeric"
            min={DAILY_LIMIT_MIN}
            max={DAILY_LIMIT_MAX}
            value={d.dailyLimit}
            onChange={(e) => set("dailyLimit", e.target.value)}
          />
        </Field>
      </div>

      {err && (
        <p role="alert" className="text-sm text-danger">
          {err}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" loading={save.isPending}>
          Save
        </Button>
        {onCancel && (
          <Button variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        )}
      </div>
    </form>
  );
}
