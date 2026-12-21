import { renderHook } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useCreatePortalTicket, useSendPortalMessage, visitorId } from "@/hooks/use-portal";
import { wrapper } from "@/test/render";
import { server } from "@/test/server";

describe("visitorId", () => {
  beforeEach(() => localStorage.clear());

  it("makes an id the server accepts (8 to 100 characters) and keeps it", () => {
    const first = visitorId();
    expect(first.length).toBeGreaterThanOrEqual(8);
    expect(first.length).toBeLessThanOrEqual(100);
    expect(visitorId()).toBe(first);
  });

  it("replaces a stored value that is too short", () => {
    localStorage.setItem("cedesk.visitor", "abc");
    expect(visitorId().length).toBeGreaterThanOrEqual(8);
  });

  it("works on a page where crypto.randomUUID does not exist (plain http)", () => {
    const real = globalThis.crypto;
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    expect(visitorId()).toMatch(/^[0-9a-f-]{36}$/);
    // Put back only crypto: unstubAllGlobals would also drop the fetch stub from the test setup.
    vi.stubGlobal("crypto", real);
  });
});

describe("portal sends", () => {
  const BASE = "http://localhost:3000/api";
  const wrap = wrapper();

  it("sends JSON when there are no files", async () => {
    let ct: string | null = null;
    server.use(
      http.post(`${BASE}/portal/tickets/t1/messages`, ({ request }) => {
        ct = request.headers.get("content-type");
        return HttpResponse.json({});
      }),
    );
    const { result } = renderHook(() => useSendPortalMessage("t1"), { wrapper: wrap });
    await result.current.mutateAsync({ body: "hi" });
    expect(ct).toContain("application/json");
  });

  it("sends multipart to with-files for a reply", async () => {
    let form: FormData | undefined;
    server.use(
      http.post(`${BASE}/portal/tickets/t1/messages/with-files`, async ({ request }) => {
        form = await request.formData();
        return HttpResponse.json({}, { status: 201 });
      }),
    );
    const { result } = renderHook(() => useSendPortalMessage("t1"), { wrapper: wrap });
    await result.current.mutateAsync({
      body: "hi",
      files: [new File(["a"], "a.txt"), new File(["b"], "b.txt")],
    });
    expect(form?.get("body")).toBe("hi");
    expect(form?.getAll("files")).toHaveLength(2);
  });

  it("sends a new ticket with files, fields as a JSON string", async () => {
    let form: FormData | undefined;
    server.use(
      http.post(`${BASE}/portal/tickets/with-files`, async ({ request }) => {
        form = await request.formData();
        return HttpResponse.json({ id: "n1" }, { status: 201 });
      }),
    );
    const { result } = renderHook(() => useCreatePortalTicket("acme"), { wrapper: wrap });
    await result.current.mutateAsync({
      message: "help",
      type_id: "ty",
      fields: { order_id: "A-1" },
      files: [new File(["a"], "a.pdf")],
    });
    expect(form?.get("message")).toBe("help");
    expect(form?.get("type_id")).toBe("ty");
    expect(form?.get("fields")).toBe(JSON.stringify({ order_id: "A-1" }));
    expect(form?.getAll("files")).toHaveLength(1);
  });
});
