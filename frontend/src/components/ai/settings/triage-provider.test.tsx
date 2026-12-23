import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { estimateText } from "@/components/ai/settings/triage-backfill";
import { TriageProviderCard } from "@/components/ai/settings/triage-provider";
import {
  draftFrom,
  emptyDraft,
  keyRequired,
  modelsOf,
  providerBody,
  providersOf,
  usageText,
} from "@/lib/ai-provider";
import type { AiProviderConfig } from "@/lib/api/triage-types";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const API = "http://localhost:3000/api";

const MODELS = [
  {
    provider: "bedrock",
    provider_name: "Amazon Bedrock",
    id: "us.amazon.nova-2-lite-v1:0",
    name: "Nova 2 Lite",
  },
  { provider: "openai", provider_name: "OpenAI", id: "gpt-5.4-mini", name: "GPT-5.4 Mini" },
  { provider: "openai", provider_name: "OpenAI", id: "gpt-5.4", name: "GPT-5.4" },
  {
    provider: "anthropic",
    provider_name: "Anthropic",
    id: "claude-haiku-5-5",
    name: "Claude Haiku 5.5",
  },
];

const EMPTY: AiProviderConfig = {
  configured: false,
  readable: true,
  provider: null,
  provider_name: null,
  model: null,
  model_name: null,
  region: null,
  key_hint: null,
  daily_limit: 500,
  tested_at: null,
  test_ok: null,
  test_message: null,
  updated_by_name: null,
  updated_at: null,
  cevanos_connected: false,
  in_use: "none",
  usage_today: null,
  usage_30_days: null,
};

const SAVED: AiProviderConfig = {
  ...EMPTY,
  configured: true,
  provider: "openai",
  provider_name: "OpenAI",
  model: "gpt-5.4-mini",
  model_name: "GPT-5.4 Mini",
  key_hint: "WXYZ",
  test_ok: null,
  updated_by_name: "Amol",
  updated_at: "2026-12-21T10:29:40+00:00",
  in_use: "own_key",
  usage_today: { calls: 12, failed: 1, input_tokens: 15400, output_tokens: 3600 },
  usage_30_days: { calls: 240, failed: 6, input_tokens: 301000, output_tokens: 71000 },
};

const me = (role = "admin") =>
  http.get(`${API}/me`, () =>
    HttpResponse.json({
      id: "m1",
      member_id: "m1",
      name: "Asha",
      email: "a@x.com",
      role,
      workspace: "acme",
      ai: false,
      ai_state: "not_connected",
    }),
  );

function mount(initial: AiProviderConfig | number) {
  const puts: unknown[] = [];
  let tests = 0;
  let deletes = 0;
  let gets = 0;
  let current = initial;
  server.use(
    me(),
    http.get(`${API}/ai/triage/provider/models`, () => HttpResponse.json({ items: MODELS })),
    http.get(`${API}/ai/triage/provider`, () =>
      ++gets && typeof current === "number"
        ? HttpResponse.json({ error: { code: "x", message: "no" } }, { status: current })
        : HttpResponse.json(current),
    ),
    http.put(`${API}/ai/triage/provider`, async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      puts.push(body);
      current = {
        ...SAVED,
        provider: body.provider as string,
        model: body.model as string,
        daily_limit: (body.daily_limit as number) ?? 500,
      };
      return HttpResponse.json(current);
    }),
    http.post(`${API}/ai/triage/provider/test`, () => {
      tests += 1;
      const r = {
        ok: false,
        message: "OpenAI refused the key. Check it and enter it again.",
        tested_at: "2026-12-21T10:31:02+00:00",
      };
      // The server saves the result: GET shows it afterwards.
      if (typeof current !== "number") {
        current = { ...current, test_ok: r.ok, test_message: r.message, tested_at: r.tested_at };
      }
      return HttpResponse.json(r);
    }),
    http.delete(`${API}/ai/triage/provider`, () => {
      deletes += 1;
      current = EMPTY;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  renderWithProviders(<TriageProviderCard />);
  return { puts, tests: () => tests, deletes: () => deletes, gets: () => gets };
}

async function pick(user: ReturnType<typeof userEvent.setup>, label: string, option: string) {
  await user.click(screen.getByLabelText(label));
  await user.click(await screen.findByText(option));
}

describe("AI provider card", () => {
  it.each([404, 403])("is hidden when the server answers %i", async (status) => {
    const { gets } = mount(status);
    await waitFor(() => expect(gets()).toBe(1));
    await waitFor(() =>
      expect(document.body.querySelector(".animate-pulse")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("AI provider")).not.toBeInTheDocument();
  });

  it("saves a first key with provider and model, and no model preselected", async () => {
    const { puts } = mount(EMPTY);
    const user = userEvent.setup();
    expect(await screen.findByText(/Use your own AI account/)).toBeInTheDocument();
    expect(screen.getByLabelText("Model")).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Choose a provider.");

    await pick(user, "Provider", "OpenAI");
    expect(screen.getByText("From platform.openai.com → API keys")).toBeInTheDocument();
    await pick(user, "Model", "GPT-5.4 Mini");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter the API key.");

    const key = screen.getByLabelText("API key");
    expect(key).toHaveAttribute("type", "password");
    expect(key).toHaveAttribute("autocomplete", "off");
    await user.type(key, "sk-test-1234");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({
      provider: "openai",
      model: "gpt-5.4-mini",
      api_key: "sk-test-1234",
      daily_limit: 500,
    });
    expect(await screen.findByText("Not tested yet")).toBeInTheDocument();
  });

  it("shows the saved key, usage and runs a test", async () => {
    const { tests } = mount(SAVED);
    const user = userEvent.setup();
    expect(
      await screen.findByText(/OpenAI · GPT-5.4 Mini · key ••••WXYZ · up to 500 runs a day/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/12 runs \(1 failed\) · 15,400 tokens in · 3,600 out/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Changed by Amol/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText(/OpenAI refused the key/)).toBeInTheDocument();
    expect(tests()).toBe(1);
  });

  it("keeps the key on Change unless one is typed", async () => {
    const { puts } = mount(SAVED);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Change" }));
    const key = screen.getByLabelText("API key");
    expect(key).toHaveValue("");
    expect(key).toHaveAttribute("placeholder", "Leave empty to keep ••••WXYZ");
    const limit = screen.getByLabelText("Daily limit");
    await user.clear(limit);
    await user.type(limit, "200");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({ provider: "openai", model: "gpt-5.4-mini", daily_limit: 200 });
  });

  it("warns about an unreadable key, a retired model and a Cevanos connection", async () => {
    mount({ ...SAVED, readable: false, cevanos_connected: true });
    expect(await screen.findByText(/can't be read anymore/)).toBeInTheDocument();
    expect(screen.getByText(/Cevanos is connected, so AI Triage uses Cevanos/)).toBeInTheDocument();
  });

  it("asks before removing the key", async () => {
    const { deletes } = mount(SAVED);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    expect(await screen.findByText("Remove the AI key?")).toBeInTheDocument();
    expect(deletes()).toBe(0);
    const buttons = screen.getAllByRole("button", { name: "Remove" });
    await user.click(buttons.at(-1)!);
    await waitFor(() => expect(deletes()).toBe(1));
  });
});

describe("own-key helpers", () => {
  it("lists providers once, in order, and the chosen provider's models", () => {
    expect(providersOf(MODELS).map((p) => p.value)).toEqual(["bedrock", "openai", "anthropic"]);
    expect(modelsOf(MODELS, "openai")).toEqual([
      { value: "gpt-5.4-mini", label: "GPT-5.4 Mini" },
      { value: "gpt-5.4", label: "GPT-5.4" },
    ]);
  });

  it("needs a key the first time, on a provider change and when unreadable", () => {
    expect(keyRequired(undefined, "openai")).toBe(true);
    expect(keyRequired(SAVED, "openai")).toBe(false);
    expect(keyRequired(SAVED, "anthropic")).toBe(true);
    expect(keyRequired({ ...SAVED, readable: false }, "openai")).toBe(true);
  });

  it("builds a Bedrock body and checks the region", () => {
    const d = {
      ...emptyDraft(),
      provider: "bedrock",
      model: "us.amazon.nova-2-lite-v1:0",
      region: "eu-west-1",
      accessKeyId: "AKIA1",
      secretAccessKey: "s3cret",
    };
    expect(providerBody(d, undefined)).toEqual({ error: expect.stringMatching(/us- region/) });
    expect(providerBody({ ...d, region: "" }, undefined)).toEqual({
      error: expect.stringMatching(/region/),
    });
    expect(providerBody({ ...d, region: "us-east-1" }, undefined)).toEqual({
      body: {
        provider: "bedrock",
        model: "us.amazon.nova-2-lite-v1:0",
        region: "us-east-1",
        access_key_id: "AKIA1",
        secret_access_key: "s3cret",
        daily_limit: 500,
      },
    });
    expect(providerBody({ ...d, region: "us-east-1", secretAccessKey: "" }, undefined)).toEqual({
      error: expect.stringMatching(/access key ID and the secret/),
    });
  });

  it("refuses a daily limit out of range", () => {
    const d = { ...draftFrom(SAVED), dailyLimit: "0" };
    expect(providerBody(d, SAVED)).toEqual({ error: expect.stringMatching(/1 to 100,000/) });
    expect(providerBody({ ...d, dailyLimit: "100001" }, SAVED)).toHaveProperty("error");
    expect(providerBody({ ...d, dailyLimit: "1.5" }, SAVED)).toHaveProperty("error");
  });

  it("doesn't keep a retired model in the form", () => {
    expect(draftFrom({ ...SAVED, model_name: null }).model).toBe("");
  });

  it("describes usage", () => {
    expect(usageText(null)).toBe("No runs");
    expect(usageText({ calls: 1, failed: 0, input_tokens: 10, output_tokens: 2 })).toBe(
      "1 run · 10 tokens in · 2 out",
    );
  });

  it("estimates a backfill in tokens and days on an own key", () => {
    expect(
      estimateText({
        tickets: 1000,
        engine: "own_key",
        credits: null,
        tokens: 1_500_000,
        tokens_per_ticket: 1500,
        days: 3,
        is_estimate: true,
        too_many: false,
      }),
    ).toBe(
      "1,000 tickets · about 1,500,000 tokens (≈1,500 a ticket) · about 3 days at your daily limit",
    );
    expect(
      estimateText({
        tickets: 10,
        engine: "own_key",
        credits: null,
        tokens: null,
        is_estimate: true,
        too_many: false,
      }),
    ).toMatch(/No estimate yet/);
  });
});
