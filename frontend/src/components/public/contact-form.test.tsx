import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { ContactForm } from "@/components/public/contact-form";
import { renderWithProviders } from "@/test/render";
import { server } from "@/test/server";

vi.mock("next/navigation", () => ({
  useParams: () => ({ workspace: "acme" }),
  usePathname: () => "/acme/contact",
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

const API = "http://localhost:3000/api/public/acme/form";

const files = {
  enabled: true,
  max_files: 5,
  max_file_bytes: 100,
  max_total_bytes: 200,
  allowed_extensions: ["png", "pdf"],
};

const serveForm = (body: object) =>
  server.use(http.get(API, () => HttpResponse.json({ types: [], ...body })));

async function fill(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText("Your name"), "Sam");
  await user.type(screen.getByLabelText("Email address"), "sam@x.com");
  await user.type(screen.getByLabelText("Message"), "Help");
}

const attach = (user: ReturnType<typeof userEvent.setup>) =>
  user.upload(
    document.querySelector<HTMLInputElement>("input[type=file]")!,
    new File(["x"], "a.png", { type: "image/png" }),
  );

const send = (user: ReturnType<typeof userEvent.setup>) =>
  user.click(screen.getByRole("button", { name: /Send message/ }));

describe("ContactForm attachments", () => {
  it.each([{}, { files: { ...files, enabled: false } }])("hides the picker for %j", async (body) => {
    serveForm(body);
    renderWithProviders(<ContactForm />);
    await screen.findByLabelText("Message");
    expect(screen.queryByText("Attach files")).toBeNull();
  });

  it("uses the JSON route without files", async () => {
    serveForm({ files });
    let type: string | null = null;
    server.use(
      http.post(API, ({ request }) => {
        type = request.headers.get("content-type");
        return HttpResponse.json({ message: "ok" }, { status: 202 });
      }),
    );
    renderWithProviders(<ContactForm />);
    const user = userEvent.setup();
    await fill(user);
    await send(user);
    await screen.findByText("Message sent");
    expect(type).toContain("application/json");
  });

  it("sends multipart with files and no Idempotency-Key", async () => {
    serveForm({ files });
    let body = "";
    let headers = new Headers();
    server.use(
      http.post(`${API}/with-files`, async ({ request }) => {
        headers = request.headers;
        body = await request.text();
        return HttpResponse.json({ message: "ok" }, { status: 202 });
      }),
    );
    renderWithProviders(<ContactForm />);
    const user = userEvent.setup();
    await fill(user);
    await attach(user);
    await send(user);
    await screen.findByText("Message sent");
    expect(headers.get("content-type")).toContain("multipart/form-data");
    expect(headers.get("idempotency-key")).toBeNull();
    for (const part of ["email", "message", "website", "files"]) {
      expect(body).toContain(`name="${part}"`);
    }
  });

  it("keeps the text and files on a 403, and lets the user remove them", async () => {
    serveForm({ files });
    server.use(
      http.post(`${API}/with-files`, () => {
        serveForm({ files: { ...files, enabled: false } });
        return HttpResponse.json(
          { error: { code: "Forbidden", message: "Files are turned off." } },
          { status: 403 },
        );
      }),
    );
    renderWithProviders(<ContactForm />);
    const user = userEvent.setup();
    await fill(user);
    await attach(user);
    await send(user);
    await screen.findByText("Files are turned off.");
    expect(screen.getByLabelText("Message")).toHaveValue("Help");
    await user.click(await screen.findByRole("button", { name: "Remove files" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Remove files" })).toBeNull());
  });
});
