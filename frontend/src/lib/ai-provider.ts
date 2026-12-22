/** Own AI key for AI Triage (refDoc/CEDESK_FRONTEND_AI_TRIAGE_OWN_KEY 1.md). Pure helpers. */

import type {
  AiKeyUsage,
  AiProviderConfig,
  AiProviderInput,
  AiProviderModel,
} from "@/lib/api/triage-types";

export const DAILY_LIMIT_MIN = 1;
export const DAILY_LIMIT_MAX = 100_000;
export const DAILY_LIMIT_DEFAULT = 500;

export const KEY_HINT: Record<string, string> = {
  openai: "From platform.openai.com → API keys",
  anthropic: "From console.anthropic.com → API keys",
  google: "From aistudio.google.com → Get API key",
  bedrock:
    "An IAM user's access key with Bedrock permissions; enable the model in the Bedrock console",
};

export const isBedrock = (provider: string | null | undefined) => provider === "bedrock";

/** The distinct providers, in the order the list gives them. */
export function providersOf(models: AiProviderModel[]): { value: string; label: string }[] {
  const seen = new Map<string, string>();
  for (const m of models) if (!seen.has(m.provider)) seen.set(m.provider, m.provider_name);
  return [...seen].map(([value, label]) => ({ value, label }));
}

/** The chosen provider's models, in list order. Show `name`, send `id`. */
export function modelsOf(models: AiProviderModel[], provider: string) {
  return models.filter((m) => m.provider === provider).map((m) => ({ value: m.id, label: m.name }));
}

export const maskedHint = (hint: string | null | undefined) => (hint ? `••••${hint}` : "");

export interface ProviderDraft {
  provider: string;
  model: string;
  region: string;
  apiKey: string;
  accessKeyId: string;
  secretAccessKey: string;
  /** As typed. */
  dailyLimit: string;
}

export const emptyDraft = (): ProviderDraft => ({
  provider: "",
  model: "",
  region: "",
  apiKey: "",
  accessKeyId: "",
  secretAccessKey: "",
  dailyLimit: String(DAILY_LIMIT_DEFAULT),
});

/** The form for Change: everything filled in but the key. */
export function draftFrom(c: AiProviderConfig): ProviderDraft {
  return {
    ...emptyDraft(),
    provider: c.provider ?? "",
    model: c.model_name ? (c.model ?? "") : "",
    region: c.region ?? "",
    dailyLimit: String(c.daily_limit ?? DAILY_LIMIT_DEFAULT),
  };
}

/**
 * Does Save need a key? The first time, when the provider changes, and when the saved key can't
 * be read any more.
 */
export function keyRequired(saved: AiProviderConfig | undefined, provider: string): boolean {
  return !saved?.configured || !saved.readable || saved.provider !== provider;
}

/** The PUT body, or the sentence saying what is wrong. */
export function providerBody(
  d: ProviderDraft,
  saved: AiProviderConfig | undefined,
): { body: AiProviderInput } | { error: string } {
  if (!d.provider) return { error: "Choose a provider." };
  if (!d.model) return { error: "Choose a model." };
  const limit = Number(d.dailyLimit);
  if (
    d.dailyLimit.trim() === "" ||
    !Number.isInteger(limit) ||
    limit < DAILY_LIMIT_MIN ||
    limit > DAILY_LIMIT_MAX
  ) {
    return {
      error: `The daily limit is ${DAILY_LIMIT_MIN} to ${DAILY_LIMIT_MAX.toLocaleString("en-US")} runs.`,
    };
  }
  const needKey = keyRequired(saved, d.provider);
  const body: AiProviderInput = { provider: d.provider, model: d.model, daily_limit: limit };

  if (isBedrock(d.provider)) {
    const region = d.region.trim();
    if (!region) return { error: "Enter the AWS region, for example us-east-1." };
    if (d.model.startsWith("us.") && !region.startsWith("us-")) {
      return { error: "This model needs a us- region, for example us-east-1." };
    }
    body.region = region;
    const id = d.accessKeyId.trim();
    const secret = d.secretAccessKey.trim();
    if (needKey && (!id || !secret)) {
      return { error: "Enter the access key ID and the secret access key." };
    }
    if (!needKey && Boolean(id) !== Boolean(secret)) {
      return { error: "Enter both the access key ID and the secret access key, or neither." };
    }
    if (id && secret) {
      body.access_key_id = id;
      body.secret_access_key = secret;
    }
  } else {
    const key = d.apiKey.trim();
    if (needKey && !key) return { error: "Enter the API key." };
    if (key) body.api_key = key;
  }
  return { body };
}

const n = (v: number) => v.toLocaleString("en-US");

/** "12 runs (1 failed) · 15,400 tokens in · 3,600 out" */
export function usageText(u: AiKeyUsage | null | undefined): string {
  if (!u || u.calls === 0) return "No runs";
  const failed = u.failed ? ` (${n(u.failed)} failed)` : "";
  return `${n(u.calls)} run${u.calls === 1 ? "" : "s"}${failed} · ${n(u.input_tokens)} tokens in · ${n(u.output_tokens)} out`;
}

/** "21 Dec 10:29" in the viewer's time zone. */
export function shortTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}
