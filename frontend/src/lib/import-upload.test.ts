import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/client";
import type { Upload, UploadFile } from "@/lib/api/import-types";
import {
  InsecureContextError,
  filesMatch,
  inUploadOrder,
  loadResume,
  missingParts,
  normalizeUpload,
  partRange,
  pool,
  saveResume,
  sendPart,
  sendMissingParts,
  sha256Hex,
  withRetry,
} from "@/lib/import-upload";
import { server } from "@/test/server";

const BASE = "http://localhost:3000/api/imports/uploads";

const file = (over: Partial<UploadFile> = {}): UploadFile => ({
  name: "a.zip",
  size: 10,
  kind: null,
  parts: 3,
  part_size: 4,
  received: [],
  ...over,
});
const upload = (files: UploadFile[]): Upload =>
  normalizeUpload({ id: "u1", source: "zendesk", format: "f", state: "receiving", files });

describe("parts", () => {
  it("cuts at the server's part size, with a short last part", () => {
    const f = file();
    expect(partRange(f, 0)).toEqual([0, 4]);
    expect(partRange(f, 2)).toEqual([8, 10]);
  });
  it("lists only the parts the server doesn't have", () => {
    expect(missingParts(file({ received: [0, 2] }))).toEqual([1]);
  });
});

describe("withRetry", () => {
  const err = (status: number) => new ApiError({ status, code: "x", message: "m" });
  it("retries a 5xx with backoff and then succeeds", async () => {
    const fn = vi.fn().mockRejectedValueOnce(err(503)).mockResolvedValueOnce("ok");
    const wait = vi.fn().mockResolvedValue(undefined);
    await expect(withRetry(fn, wait)).resolves.toBe("ok");
    expect(wait).toHaveBeenCalledWith(1000);
  });
  it("does not retry another 4xx", async () => {
    const fn = vi.fn().mockRejectedValue(err(409));
    await expect(withRetry(fn, async () => {})).rejects.toMatchObject({ status: 409 });
    expect(fn).toHaveBeenCalledTimes(1);
  });
  it("gives up after four waits", async () => {
    const fn = vi.fn().mockRejectedValue(err(500));
    const wait = vi.fn().mockResolvedValue(undefined);
    await expect(withRetry(fn, wait)).rejects.toBeInstanceOf(ApiError);
    expect(wait.mock.calls.map((c) => c[0])).toEqual([1000, 2000, 4000, 8000]);
  });
});

describe("pool", () => {
  it("never runs more than the limit at once", async () => {
    let live = 0;
    let peak = 0;
    await pool([1, 2, 3, 4, 5, 6], 2, async () => {
      peak = Math.max(peak, ++live);
      await new Promise((r) => setTimeout(r, 1));
      live--;
    });
    expect(peak).toBe(2);
  });
});

describe("sendMissingParts", () => {
  it("sends only the missing parts, cut at part_size, with their SHA-256", async () => {
    const sent: { n: string; len: number; sha: string | null }[] = [];
    server.use(
      http.put(`${BASE}/u1/files/0/parts/:n`, async ({ params, request }) => {
        sent.push({
          n: String(params.n),
          len: (await request.arrayBuffer()).byteLength,
          sha: request.headers.get("x-content-sha256"),
        });
        return HttpResponse.json({ replayed: false });
      }),
    );
    const u = upload([file({ received: [0] })]);
    const done: number[] = [];
    await sendMissingParts(u, [new File(["0123456789"], "a.zip")], (_i, n) => done.push(n));
    expect(sent.map((s) => [s.n, s.len]).sort()).toEqual([
      ["1", 4],
      ["2", 2],
    ]);
    expect(sent.every((s) => /^[0-9a-f]{64}$/.test(s.sha ?? ""))).toBe(true);
    expect(done.sort()).toEqual([1, 2]);
  });

  it("retries a part that failed with 503, but not one refused with 409", async () => {
    let tries = 0;
    server.use(
      http.put(`${BASE}/u1/files/0/parts/0`, () =>
        ++tries < 2
          ? HttpResponse.json({ error: { message: "busy" } }, { status: 503 })
          : HttpResponse.json({ replayed: true }),
      ),
    );
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const p = sendMissingParts(
      upload([file({ size: 3, parts: 1 })]),
      [new File(["abc"], "a.zip")],
      () => {},
    );
    await vi.advanceTimersByTimeAsync(1100);
    await p;
    vi.useRealTimers();
    expect(tries).toBe(2);

    let conflicts = 0;
    server.use(
      http.put(`${BASE}/u1/files/0/parts/0`, () => {
        conflicts++;
        return HttpResponse.json({ error: { message: "different bytes" } }, { status: 409 });
      }),
    );
    await expect(
      sendMissingParts(
        upload([file({ size: 3, parts: 1 })]),
        [new File(["abc"], "a.zip")],
        () => {},
      ),
    ).rejects.toMatchObject({ status: 409, message: "different bytes" });
    expect(conflicts).toBe(1);
  });
});

describe("resume", () => {
  it("matches the same files by name and size, in any order", () => {
    const u = upload([file({ name: "a", size: 1 }), file({ name: "b", size: 2 })]);
    const a = new File(["x"], "a");
    const b = new File(["xy"], "b");
    expect(filesMatch(u, [b, a])).toBe(true);
    expect(filesMatch(u, [a])).toBe(false);
    expect(filesMatch(u, [a, new File(["xyz"], "b")])).toBe(false);
    expect(inUploadOrder(u, [b, a]).map((f) => f.name)).toEqual(["a", "b"]);
  });
});

describe("normalizeUpload", () => {
  it("reads problems with the member inside a ZIP, and the report", () => {
    const u = normalizeUpload({
      id: "u",
      state: "receiving",
      problems: [{ file: "x.zip", reason: "bad json", line: 4, member: "tickets.json" }],
      connection: { id: "c1", label: "acme.zendesk.com" },
      report: {
        counts: { tickets: 3 },
        account: "acme.zendesk.com",
        attachments_not_copyable: 2,
        incomplete: { comments_absent: 1, ticket_ids: ["7"] },
      },
    });
    expect(u.problems[0]).toMatchObject({ member: "tickets.json", line: 4 });
    expect(u.connection?.id).toBe("c1");
    expect(u.report?.attention.attachments_not_copyable).toBe(2);
    expect(u.report?.incomplete.ticket_ids).toEqual(["7"]);
  });
});

describe("saved upload", () => {
  it("round-trips with its source", () => {
    saveResume({ id: "u1", source: "zendesk", files: [{ name: "a.zip", size: 3 }] });
    expect(loadResume()).toEqual({
      id: "u1",
      source: "zendesk",
      files: [{ name: "a.zip", size: 3 }],
    });
    saveResume(null);
    expect(loadResume()).toBeNull();
  });
});

describe("sha256Hex without crypto.subtle (plain HTTP)", () => {
  it("throws a clear error, not a TypeError", async () => {
    const real = globalThis.crypto;
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    const err = await sha256Hex(new Blob(["x"])).catch((e) => e);
    vi.stubGlobal("crypto", real); // not unstubAllGlobals: that drops the test setup's fetch stub
    expect(err).toBeInstanceOf(InsecureContextError);
    expect(err.message).toBe("Uploads need a secure (HTTPS) connection.");
  });
});

describe("sendPart hash header", () => {
  const f = file({ size: 3, parts: 1, part_size: 3 });
  const put = (seen: { sha: string | null | undefined }) =>
    server.use(
      http.put(`${BASE}/u1/files/0/parts/0`, ({ request }) => {
        seen.sha = request.headers.get("x-content-sha256");
        return HttpResponse.json({});
      }),
    );

  it("sends no X-Content-SHA256 without crypto.subtle (plain HTTP)", async () => {
    const seen = { sha: undefined as string | null | undefined };
    put(seen);
    const real = globalThis.crypto;
    vi.stubGlobal("crypto", { getRandomValues: real.getRandomValues.bind(real) });
    try {
      await sendPart("u1", 0, f, new File(["abc"], "a.zip"), 0);
    } finally {
      vi.stubGlobal("crypto", real);
    }
    expect(seen.sha).toBeNull();
  });

  it("sends the correct hash when crypto.subtle exists", async () => {
    const seen = { sha: undefined as string | null | undefined };
    put(seen);
    await sendPart("u1", 0, f, new File(["abc"], "a.zip"), 0);
    // SHA-256 of "abc"
    expect(seen.sha).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  });
});
