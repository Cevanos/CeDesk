/** Chunked, resumable file upload for imports. Pure logic: no React. */

import { ApiError, api, request } from "@/lib/api/client";
import type { Upload, UploadFile, UploadProblem } from "@/lib/api/import-types";

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const num = (v: unknown, d = 0) => (typeof v === "number" && Number.isFinite(v) ? v : d);
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const strs = (v: unknown) =>
  list(v)
    .map((x) => (isObj(x) ? (str(x.message) ?? "") : String(x)))
    .filter(Boolean);

function numberMap(v: unknown): Record<string, number> {
  const out: Record<string, number> = {};
  if (isObj(v)) for (const [k, n] of Object.entries(v)) if (typeof n === "number") out[k] = n;
  return out;
}

export function normalizeUpload(raw: unknown): Upload {
  const r: Obj = isObj(raw) ? raw : {};
  // Gorgias nests warnings, problems and the report under `validation`.
  const val: Obj = isObj(r.validation) ? r.validation : {};
  const repSrc = r.report ?? val.report;
  const rep = isObj(repSrc) ? repSrc : null;
  const inc = rep && isObj(rep.incomplete) ? rep.incomplete : {};
  const conn = isObj(r.connection) ? r.connection : null;
  return {
    id: String(r.id ?? ""),
    source: str(r.source) ?? "",
    format: str(r.format) ?? "",
    state: (str(r.state) ?? "receiving") as Upload["state"],
    files: list(r.files).map((f): UploadFile => {
      const o: Obj = isObj(f) ? f : {};
      return {
        name: str(o.name) ?? "",
        size: num(o.size),
        kind: str(o.kind),
        parts: num(o.parts),
        part_size: num(o.part_size),
        received: list(o.received).filter((n): n is number => typeof n === "number"),
      };
    }),
    problems: list(r.problems ?? val.problems).map((p): UploadProblem => {
      const o: Obj = isObj(p) ? p : {};
      return {
        file: str(o.file) ?? "",
        reason: str(o.reason) ?? "",
        line: typeof o.line === "number" ? o.line : null,
        member: str(o.member),
        code: str(o.code),
        acceptable: o.acceptable === true,
      };
    }),
    warnings: strs(r.warnings ?? val.warnings),
    counts: numberMap(r.counts),
    report: rep
      ? {
          counts: numberMap(rep.counts),
          statuses: strs(rep.statuses),
          priorities: strs(rep.priorities),
          channels: strs(rep.channels),
          first_created_at: str(rep.first_created_at),
          last_created_at: str(rep.last_created_at),
          account: str(rep.account),
          attention: {
            ...numberMap(rep.attention),
            ...Object.fromEntries(
              [
                "attachments_not_copyable",
                "deleted_tickets",
                "duplicate_tickets",
                "unsupported_records",
                "missing_users",
                "missing_organizations",
                "unknown_authors",
              ]
                .filter((k) => typeof rep[k] === "number")
                .map((k) => [k, rep[k] as number]),
            ),
          },
          incomplete: {
            comments_absent: num(inc.comments_absent),
            ticket_ids: strs(inc.ticket_ids),
          },
          files: list(rep.files),
          inputs: list(rep.inputs),
          warnings: strs(rep.warnings),
          raw: rep,
        }
      : null,
    connection: conn
      ? { id: String(conn.id ?? ""), label: str(conn.label) }
      : str(r.connection_id)
        ? { id: String(r.connection_id), label: null }
        : null,
  };
}

/** Part numbers a file still needs, in order. */
export function missingParts(file: UploadFile): number[] {
  const have = new Set(file.received);
  const out: number[] = [];
  for (let n = 0; n < file.parts; n++) if (!have.has(n)) out.push(n);
  return out;
}

/** The byte range of a part, cut at the server's part size. */
export function partRange(file: UploadFile, n: number): [number, number] {
  return [n * file.part_size, Math.min((n + 1) * file.part_size, file.size)];
}

/** The browser has no `crypto.subtle` on a plain-HTTP page, so a part can't be hashed. */
export class InsecureContextError extends Error {
  constructor() {
    super("Uploads need a secure (HTTPS) connection.");
    this.name = "InsecureContextError";
  }
}

/** False on a plain-HTTP page (other than localhost), where parts can't be hashed. */
export const canHash = () => typeof crypto !== "undefined" && !!crypto.subtle;

export async function sha256Hex(blob: Blob): Promise<string> {
  if (!canHash()) throw new InsecureContextError();
  const digest = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Network errors, 5xx and 429 are worth another go. Any other 4xx is not. */
export const retryable = (e: unknown) =>
  e instanceof ApiError && (e.status === 0 || e.status === 429 || e.status >= 500);

export const BACKOFF_MS = [1000, 2000, 4000, 8000];

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export async function withRetry<T>(
  fn: () => Promise<T>,
  wait: (ms: number) => Promise<unknown> = sleep,
): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await fn();
    } catch (e) {
      if (!retryable(e) || attempt >= BACKOFF_MS.length) throw e;
      await wait(BACKOFF_MS[attempt]!);
    }
  }
}

export async function sendPart(
  uploadId: string,
  fileIndex: number,
  file: UploadFile,
  blob: File,
  n: number,
): Promise<void> {
  const [from, to] = partRange(file, n);
  const slice = blob.slice(from, to);
  // On HTTPS/localhost send the part's SHA-256 so the server checks it.
  // On plain HTTP the browser has no crypto.subtle: send without it (the server hashes it itself).
  const headers: Record<string, string> = { "Content-Type": "application/octet-stream" };
  if (canHash()) headers["X-Content-SHA256"] = await sha256Hex(slice);
  const send = () =>
    request(`imports/uploads/${uploadId}/files/${fileIndex}/parts/${n}`, {
      method: "PUT",
      body: slice,
      headers,
    });
  try {
    await withRetry(send);
  } catch (e) {
    // A part whose bytes did not match is retried once; then the server's words are shown.
    if (e instanceof ApiError && e.status === 422) await send();
    else throw e;
  }
}

/** Runs `worker` over `items` with at most `limit` in flight; stops at the first failure. */
export async function pool<T>(items: T[], limit: number, worker: (x: T) => Promise<void>) {
  let next = 0;
  let failed: unknown = null;
  let hasFailed = false;
  const lane = async () => {
    while (!hasFailed && next < items.length) {
      const item = items[next++]!;
      try {
        await worker(item);
      } catch (e) {
        if (!hasFailed) {
          hasFailed = true;
          failed = e;
        }
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, lane));
  if (hasFailed) throw failed;
}

/** Sends every missing part of every file. `onProgress` gets the part counts after each part. */
export async function sendMissingParts(
  upload: Upload,
  files: File[],
  onPart: (fileIndex: number, n: number) => void,
  concurrency = 3,
) {
  const jobs: { i: number; n: number }[] = [];
  upload.files.forEach((f, i) => missingParts(f).forEach((n) => jobs.push({ i, n })));
  await pool(jobs, concurrency, async ({ i, n }) => {
    await sendPart(upload.id, i, upload.files[i]!, files[i]!, n);
    onPart(i, n);
  });
}

export const getUpload = async (id: string) =>
  normalizeUpload(await api.get<unknown>(`imports/uploads/${id}`));

/** Do the picked files match what the upload started with (same names, same sizes, same order)? */
export function filesMatch(upload: Upload, picked: File[]): boolean {
  if (picked.length !== upload.files.length) return false;
  const want = upload.files.map((f) => `${f.name}:${f.size}`).sort();
  const got = picked.map((f) => `${f.name}:${f.size}`).sort();
  return want.every((x, i) => x === got[i]);
}

/** Put the picked files in the order the upload lists them. */
export function inUploadOrder(upload: Upload, picked: File[]): File[] {
  const pool = [...picked];
  return upload.files.map((f) => {
    const at = pool.findIndex((p) => p.name === f.name && p.size === f.size);
    return pool.splice(at, 1)[0]!;
  });
}

export const RESUME_KEY = "cedesk.import-upload";
export interface SavedUpload {
  id: string;
  /** The import source (e.g. "zendesk"), so another source's screen ignores this record. */
  source: string;
  files: { name: string; size: number }[];
}
export function saveResume(s: SavedUpload | null) {
  try {
    if (s) localStorage.setItem(RESUME_KEY, JSON.stringify(s));
    else localStorage.removeItem(RESUME_KEY);
  } catch {
    /* storage may be blocked */
  }
}
export function loadResume(): SavedUpload | null {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(RESUME_KEY) ?? "null");
    return isObj(v) && typeof v.id === "string" && Array.isArray(v.files)
      ? (v as unknown as SavedUpload)
      : null;
  } catch {
    return null;
  }
}
