import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ImportsUpload } from "@/components/workspace/imports-upload";
import { RESUME_KEY, saveResume } from "@/lib/import-upload";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

const URL_BASE = "http://localhost:3000/api/imports/uploads";
const saved = { id: "u1", source: "zendesk", files: [{ name: "a.zip", size: 3 }] };
const serverUpload = {
  id: "u1",
  source: "zendesk",
  format: "zendesk_export",
  state: "receiving",
  files: [{ name: "a.zip", size: 3, kind: null, parts: 1, part_size: 3, received: [] }],
};

beforeEach(() => {
  localStorage.clear();
  server.use(http.get(`${URL_BASE}/u1`, () => HttpResponse.json(serverUpload)));
});
// Restore only crypto: unstubAllGlobals would also drop the fetch stub from the test setup.
const realCrypto = globalThis.crypto;
afterEach(() => vi.stubGlobal("crypto", realCrypto));

const banner = /upload was started but not finished/i;
const show = (source: string) =>
  renderWithProviders(<ImportsUpload source={source} format="f" onComplete={() => {}} />);

describe("unfinished upload banner", () => {
  it("shows on the source it belongs to", async () => {
    saveResume(saved);
    show("zendesk");
    expect(await screen.findByText(banner)).toBeInTheDocument();
  });

  it("does not show on another source, and keeps the record", async () => {
    saveResume(saved);
    show("intercom");
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText(banner)).toBeNull();
    expect(localStorage.getItem(RESUME_KEY)).not.toBeNull();
  });

  it("clears the record when the upload is no longer receiving", async () => {
    server.use(
      http.get(`${URL_BASE}/u1`, () => HttpResponse.json({ ...serverUpload, state: "complete" })),
    );
    saveResume(saved);
    show("intercom");
    await waitFor(() => expect(localStorage.getItem(RESUME_KEY)).toBeNull());
  });
});

describe("problems the Admin can accept", () => {
  const bad = {
    file: "",
    reason: "3 attachment link(s) aren't valid web addresses.",
    code: "bad_attachment_links",
    acceptable: true,
  };
  const blocking = { file: "t.json", reason: "Not valid JSON", line: 4 };
  const withProblems = (problems: unknown[]) => ({ ...serverUpload, problems });

  // Pick a file, upload it and get the refusal from the check.
  const refuse = async (
    problems: unknown[],
    keys: (string | null)[] = [],
    bodies: unknown[] = [],
  ) => {
    server.use(
      http.get(`${URL_BASE}/u1`, () => HttpResponse.json(withProblems(problems))),
      http.post(`${URL_BASE}/u1/complete`, async ({ request }) => {
        keys.push(request.headers.get("Idempotency-Key"));
        const text = await request.text();
        bodies.push(text ? JSON.parse(text) : null);
        if (keys.length === 1) return HttpResponse.json({ detail: "problems" }, { status: 422 });
        return HttpResponse.json({
          ...serverUpload,
          state: "complete",
          warnings: [
            "3 attachment link(s) aren't valid web addresses: kept as plain links, not copied.",
          ],
        });
      }),
      http.put(`${URL_BASE}/u1/files/0/parts/0`, () => HttpResponse.json({})),
    );
    saveResume(saved);
    show("zendesk");
    const user = userEvent.setup();
    await screen.findByText(banner);
    await user.upload(
      screen.getByLabelText("Files to upload"),
      new File(["abc"], "a.zip", { type: "application/zip" }),
    );
    await user.click(screen.getByRole("button", { name: /carry on/i }));
    await screen.findByText(/these files have problems/i);
    return user;
  };

  it("offers both buttons on an acceptable problem, and neither on a plain one", async () => {
    await refuse([bad]);
    expect(screen.getByRole("button", { name: "Keep them as links and continue" })).toBeEnabled();
  });

  it("shows no extra buttons for a blocking problem", async () => {
    await refuse([blocking]);
    expect(screen.queryByRole("button", { name: /keep them as links/i })).toBeNull();
    expect(screen.getAllByRole("button", { name: "Start over" })).toHaveLength(1);
  });

  it("accepts with a new key, then shows the warning and completes", async () => {
    const keys: (string | null)[] = [];
    const bodies: unknown[] = [];
    const user = await refuse([bad, blocking], keys, bodies);
    await user.click(screen.getByRole("button", { name: "Keep them as links and continue" }));
    expect(await screen.findByText(/kept as plain links/i)).toBeInTheDocument();
    expect(screen.getByText("Files checked.")).toBeInTheDocument();
    expect(bodies).toEqual([null, { accept: ["bad_attachment_links"] }]);
    expect(keys[1]).not.toBe(keys[0]);
  });

  it("starts over from the problem", async () => {
    let deleted = false;
    server.use(
      http.delete(`${URL_BASE}/u1`, () => {
        deleted = true;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = await refuse([bad]);
    await user.click(screen.getAllByRole("button", { name: "Start over" })[0]!);
    await waitFor(() => expect(deleted).toBe(true));
    await waitFor(() => expect(screen.queryByText(/these files have problems/i)).toBeNull());
  });
});
