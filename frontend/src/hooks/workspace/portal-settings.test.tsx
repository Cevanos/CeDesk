import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { usePortalSettings, useSavePortalSettings } from "@/hooks/workspace/portal-settings";
import { wrapper } from "@/test/render";
import { server } from "@/test/server";

const URL = "http://localhost:3000/api/portal-settings";

describe("portal settings: customer_files", () => {
  it("defaults to on when the server omits it, and reads false", async () => {
    server.use(http.get(URL, () => HttpResponse.json({ allowed_domains: [] })));
    const a = renderHook(() => usePortalSettings(), { wrapper: wrapper() });
    await waitFor(() => expect(a.result.current.data?.customer_files).toBe(true));

    server.use(http.get(URL, () => HttpResponse.json({ customer_files: false })));
    const b = renderHook(() => usePortalSettings(), { wrapper: wrapper() });
    await waitFor(() => expect(b.result.current.data?.customer_files).toBe(false));
  });

  it("keeps contact form files off unless the server says on", async () => {
    server.use(http.get(URL, () => HttpResponse.json({})));
    const { result } = renderHook(() => usePortalSettings(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.data?.web_form_files).toBe(false));
  });

  it("sends the switch on save", async () => {
    let body: Record<string, unknown> | undefined;
    server.use(
      http.put(URL, async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(body);
      }),
    );
    const { result } = renderHook(() => useSavePortalSettings(), { wrapper: wrapper() });
    await result.current.mutateAsync({
      allowed_domains: [],
      csat_survey: false,
      web_form: false,
      show_owner: true,
      customer_files: false,
      web_form_files: true,
    });
    expect(body?.customer_files).toBe(false);
    expect(body?.web_form_files).toBe(true);
  });
});
