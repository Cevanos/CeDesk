import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { intentProblem } from "@/components/ai/settings/triage-intents";
import { TriageTab } from "@/components/ai/settings/triage-tab";
import { ESCALATION_REASONS } from "@/lib/api/triage-types";
import { changedSettings, keywordsToText, textToKeywords, textToSkills } from "@/lib/triage";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const API = "http://localhost:3000/api";

const settings = {
  mode: "off",
  capabilities: ["intent", "urgency"],
  thresholds: { intent: 0.7, urgency: 0.85 },
  channels: ["email"],
  send_history: true,
  store_summary: true,
  retention_days: 180,
  debounce_seconds: 60,
  max_runs_per_ticket_day: 10,
  retriage_on_reply: true,
  rules_in_suggest: false,
  observe_visible_to_agents: false,
};

function mount(aiState = "ok") {
  const puts: unknown[] = [];
  server.use(
    http.get(`${API}/me`, () =>
      HttpResponse.json({
        id: "m1",
        member_id: "m1",
        name: "Asha",
        email: "a@x.com",
        role: "admin",
        workspace: "acme",
        ai: true,
        ai_state: "ok",
        ai_features: { triage: { state: "available" } },
      }),
    ),
    http.get(`${API}/ai/triage/settings`, () =>
      HttpResponse.json({
        settings,
        automatic_allowed: false,
        ai_state: aiState,
        updated_at: null,
      }),
    ),
    http.get(`${API}/ai/triage/stats`, () =>
      HttpResponse.json({ runs: 120, applied: 80, latency_p50_ms: 2100, credits: null }),
    ),
    http.get(`${API}/triage/intents`, () => HttpResponse.json({ items: [] })),
    http.get(`${API}/ai/triage/provider`, () =>
      HttpResponse.json({ error: { code: "not_found", message: "Not found" } }, { status: 404 }),
    ),
    http.get(`${API}/ai/triage/accuracy`, () =>
      HttpResponse.json({
        days: 30,
        runs_applied: 412,
        fields: [
          {
            field: "intent",
            accepted: 120,
            rejected: 8,
            corrected: 14,
            edited_after: 5,
            accuracy: 0.816,
          },
        ],
      }),
    ),
    http.put(`${API}/ai/triage/settings`, async ({ request }) => {
      const body = await request.json();
      puts.push(body);
      return HttpResponse.json({
        settings: { ...settings, ...(body as object) },
        automatic_allowed: false,
        ai_state: aiState,
        updated_at: "now",
      });
    }),
  );
  renderWithProviders(<TriageTab />);
  return puts;
}

describe("Triage settings tab", () => {
  it("sends only the keys that changed", async () => {
    const puts = mount();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: /Observe/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({ mode: "observe" });
  });

  it("shows the accuracy table", async () => {
    mount();
    expect(await screen.findByText("82%")).toBeInTheDocument();
    expect(screen.getByText("Changed soon after")).toBeInTheDocument();
  });

  it("saves escalation words and language skills, and rejects an unknown reason", async () => {
    const puts = mount();
    const user = userEvent.setup();
    const kw = await screen.findByLabelText("Escalation words");
    await user.type(kw, "nonsense: foo");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/start each line with a reason/);
    expect(puts).toHaveLength(0);
    await user.clear(kw);
    await user.type(kw, "legal: lawyer, court");
    await user.type(screen.getByLabelText("Language skills"), "de = german");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({
      escalation_keywords: { legal: ["lawyer", "court"] },
      language_skills: { de: "german" },
    });
  });

  it("greys out Automatic while the server does not allow it", async () => {
    mount();
    const auto = await screen.findByRole("radio", { name: /Automatic/ });
    expect(auto).toBeDisabled();
    expect(screen.getByText("Not available yet")).toBeInTheDocument();
  });

  it("sends a threshold as a fraction and refuses one out of range", async () => {
    const puts = mount();
    const user = userEvent.setup();
    const box = await screen.findByLabelText("Intent threshold in percent");
    await user.clear(box);
    await user.type(box, "40");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/50 to 99%/);
    expect(puts).toHaveLength(0);
    await user.clear(box);
    await user.type(box, "90");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({ thresholds: { intent: 0.9, urgency: 0.85 } });
  });

  it("disables the mode picker and says to connect Cevanos when AI is not connected", async () => {
    mount("not_connected");
    expect(
      await screen.findByText(/Connect Cevanos to use AI Triage, or add your own AI key/),
    ).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Observe/ })).toBeDisabled();
  });
});

describe("keyword text", () => {
  it("round-trips", () => {
    const { value, bad } = textToKeywords("legal: lawyer, court\nabuse: idiot", ESCALATION_REASONS);
    expect(bad).toEqual([]);
    expect(keywordsToText(value)).toBe("legal: lawyer, court\nabuse: idiot");
    expect(textToSkills("de = german, fr = french").value).toEqual({ de: "german", fr: "french" });
    expect(textToSkills("de german").bad).toHaveLength(1);
  });
});

describe("intentProblem", () => {
  const ok = { key: "refund_request", label: "Refund", description: "", category: "" };
  it("accepts a good intent", () => expect(intentProblem(ok, false)).toBeNull());
  it("checks the key", () => {
    expect(intentProblem({ ...ok, key: "Refund Request" }, false)).toMatch(/key/i);
    expect(intentProblem({ ...ok, key: "a" }, false)).toMatch(/key/i);
    // The key can't change, so editing doesn't check it.
    expect(intentProblem({ ...ok, key: "A" }, true)).toBeNull();
  });
  it("checks the label and the description", () => {
    expect(intentProblem({ ...ok, label: " " }, false)).toMatch(/label/i);
    expect(intentProblem({ ...ok, label: "x".repeat(61) }, false)).toMatch(/label/i);
    expect(intentProblem({ ...ok, description: "x".repeat(301) }, false)).toMatch(/description/i);
  });
});

describe("changedSettings", () => {
  it("lists only what differs", () => {
    const next = { ...settings, mode: "suggest", channels: ["email", "chat"] } as never;
    expect(changedSettings(settings as never, next)).toEqual({
      mode: "suggest",
      channels: ["email", "chat"],
    });
  });
});
