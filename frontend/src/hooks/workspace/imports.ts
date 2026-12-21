"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, api, createIdempotency, listOf } from "@/lib/api/client";
import type {
  ConnectionInfo,
  FieldChoice,
  FieldOutcome,
  FieldStatus,
  Upload,
} from "@/lib/api/import-types";
import { queryKeys } from "@/lib/api/query-keys";
import type {
  ImportConnection,
  ImportDiscovery,
  ImportDryRun,
  ImportFailurePage,
  ImportCheckPage,
  ImportCheckState,
  ImportGroup,
  ImportKind,
  ImportReport,
  ImportRun,
  ImportRecheckResult,
} from "@/lib/api/types";
import type {
  RuleCompatibility,
  RuleImportItem,
  RuleImportReport,
  RuleOutcome,
} from "@/lib/api/zendesk-rules-types";
import { normalizeUpload } from "@/lib/import-upload";

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const text = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const strings = (v: unknown): string[] =>
  Array.isArray(v)
    ? v.map((x) => (isObj(x) ? (text(x.message) ?? "") : String(x))).filter(Boolean)
    : [];

function numbers(v: unknown): Record<string, number> {
  const out: Record<string, number> = {};
  if (isObj(v)) {
    for (const [k, n] of Object.entries(v)) if (typeof n === "number") out[k] = n;
  }
  return out;
}

/** 4xx means the server understood and refused: the same Idempotency-Key must not be reused. */
const clientError = (e: unknown) => e instanceof ApiError && e.status >= 400 && e.status < 500;

const names = (v: unknown): string[] =>
  Array.isArray(v)
    ? v
        .map((x) => (isObj(x) ? (text(x.source) ?? text(x.name) ?? text(x.key) ?? "") : String(x)))
        .filter(Boolean)
    : [];

/** The field names are not pinned down in the plan, so accept the likely spellings. */
export function normalizeDiscovery(raw: unknown): ImportDiscovery {
  const r: Obj = isObj(raw) ? raw : {};
  const groups: ImportGroup[] = listOf<Obj>(r.groups).map((g) => ({
    id: String(g.external_id ?? g.id ?? g.group_id ?? ""),
    name: text(g.name) ?? text(g.label) ?? String(g.external_id ?? g.id ?? ""),
    suggested_team_id:
      text(g.suggested_team_id) ?? text(g.team_id) ?? text(g.suggested_team) ?? null,
  }));
  // `statuses` is now a list of Freshdesk custom statuses; only an object is a status map.
  const sm = r.status_map ?? (isObj(r.statuses) ? r.statuses : undefined);
  const status_map = isObj(sm)
    ? Object.entries(sm).map(([from, to]) => ({ from, to: String(to) }))
    : listOf<Obj>(sm).map((s) => ({
        from: String(s.from ?? s.source ?? ""),
        to: String(s.to ?? s.target ?? ""),
      }));
  return {
    counts: numbers(r.counts),
    groups: groups.filter((g) => g.id),
    status_map,
    warnings: strings(r.warnings),
    ai: isObj(r.ai)
      ? {
          state: text(r.ai.state) ?? "not_connected",
          reason: text(r.ai.reason),
          suggestions: r.ai.suggestions,
        }
      : null,
    statuses: listOf<Obj>(Array.isArray(r.statuses) ? r.statuses : [])
      .map((x) => ({ code: String(x.code ?? ""), label: text(x.label) ?? String(x.code ?? "") }))
      .filter((x) => x.code),
    source_tags: names(r.tags ?? r.source_tags),
    source_fields: names(r.fields ?? r.source_fields),
  };
}

export function normalizeDryRun(raw: unknown): ImportDryRun {
  const r: Obj = isObj(raw) ? raw : {};
  return {
    will_create: numbers(r.will_create),
    already_imported: numbers(r.already_imported),
    warnings: strings(r.warnings),
    fields: normalizeFields(r.fields),
  };
}

const FIELD_STATUSES: FieldStatus[] = [
  "builtin",
  "exact",
  "needs_choice",
  "unsupported",
  "over_limit",
];
const FIELD_CHOICES: FieldChoice[] = ["keep", "text", "select", "tags", "skip"];

export function normalizeFields(raw: unknown): FieldOutcome[] {
  return listOf<Obj>(Array.isArray(raw) ? raw : [])
    .map((f) => ({
      ref: String(f.ref ?? ""),
      label: text(f.label) ?? String(f.ref ?? ""),
      entity: text(f.entity) ?? "ticket",
      source_kind: text(f.source_kind) ?? "",
      target_key: text(f.target_key),
      target_kind: text(f.target_kind),
      reuse: f.reuse === true,
      status: (FIELD_STATUSES as string[]).includes(String(f.status))
        ? (f.status as FieldStatus)
        : "needs_choice",
      note: text(f.note),
      allowed: (Array.isArray(f.allowed) ? f.allowed : []).filter((c): c is FieldChoice =>
        (FIELD_CHOICES as string[]).includes(String(c)),
      ),
    }))
    .filter((f) => f.ref);
}

/** Rows the Admin must decide before the import can start. */
export const needsDecision = (f: FieldOutcome) =>
  f.status === "needs_choice" || f.status === "unsupported" || f.status === "over_limit";

const int = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

export function normalizeReport(raw: unknown): ImportReport | null {
  if (!isObj(raw)) return null;
  const reconciliation: ImportReport["reconciliation"] = {};
  if (isObj(raw.reconciliation)) {
    for (const [k, v] of Object.entries(raw.reconciliation)) {
      if (!isObj(v)) continue;
      reconciliation[k] = {
        in_source: int(v.in_source),
        accounted_for: int(v.accounted_for) ?? 0,
        difference: int(v.difference),
      };
    }
  }
  return {
    open_failures: int(raw.open_failures) ?? 0,
    losses: listOf<Obj>(raw.losses).map((l) => ({
      key: String(l.key ?? ""),
      count: int(l.count) ?? 0,
      meaning: text(l.meaning) ?? String(l.key ?? ""),
    })),
    warnings: strings(raw.warnings),
    reconciliation,
  };
}

export function normalizeRun(raw: unknown): ImportRun {
  const r: Obj = isObj(raw) && isObj(raw.run) ? raw.run : isObj(raw) ? raw : {};
  const counts: ImportRun["counts"] = {};
  if (isObj(r.counts)) {
    for (const [k, v] of Object.entries(r.counts)) {
      if (typeof v === "number") counts[k] = v;
      else if (isObj(v)) counts[k] = numbers(v);
    }
  }
  // History rows carry `result` (running / finished / syncing / failed) instead of `state`.
  const resultMap: Record<string, ImportRun["state"]> = {
    finished: "done",
    syncing: "done",
    failed: "failed",
    running: "running",
  };
  const result = text(r.result);
  const explicitState = text(r.state) ?? text(r.status);
  const state = (explicitState ??
    (result ? (resultMap[result] ?? result) : "queued")) as ImportRun["state"];
  return {
    id: String(r.id ?? ""),
    connection_id: text(r.connection_id),
    source: text(r.source) ?? "",
    label: text(r.label) ?? text(r.account),
    state,
    kinds: strings(r.kinds),
    counts,
    // A failed run can keep `sync_on: true`; History rows say `result`, which has the last word.
    sync_on: result ? result === "syncing" : r.sync_on === true,
    last_sync_at: text(r.last_sync_at),
    last_error: text(r.last_error),
    started_by: text(r.started_by_name) ?? text(r.started_by),
    started_at: text(r.started_at) ?? text(r.created_at),
    finished_at: text(r.finished_at),
    outcome: text(r.outcome),
    retry_attempts: int(r.retry_attempts) ?? 0,
    report: normalizeReport(r.report),
    open_checks: int(r.open_checks) ?? 0,
    signed_off_at: text(r.signed_off_at),
    signed_off_by_id: text(r.signed_off_by_id),
    signed_off_by: text(r.signed_off_by),
    sign_off_note: text(r.sign_off_note),
    accepted_exceptions: int(r.accepted_exceptions),
  };
}

export interface RunOptions {
  kinds?: ImportKind[];
  team_map?: Record<string, string | null>;
  /** {source tag: CeDesk tag | null}; null drops it. Works without AI. */
  tag_map?: Record<string, string | null>;
  /** {source field: CeDesk field key | null}; null drops it. Works without AI. */
  field_map?: Record<string, string | null>;
  /** Freshdesk: {status code: open | pending | resolved}. Sent with the dry run and the run. */
  status_map?: Record<string, string>;
  /** {field ref: keep | text | select | tags | skip}. */
  field_plan?: Record<string, FieldChoice>;
}

export function useConnectImport() {
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: (v: {
      source: string;
      settings: Record<string, string>;
      credentials: Record<string, string>;
    }) => api.post<ImportConnection>("imports/connections", v, idem.header(JSON.stringify(v))),
    meta: { silent: true },
    onSuccess: () => idem.done(),
    onError: (e) => {
      if (clientError(e)) idem.done();
    },
  });
}

/** The CSV goes as the raw request body (not a form), named in the query string. */
export function useUploadImportCsv() {
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: async (file: File) => {
      const print = `${file.name}:${file.size}:${file.lastModified}`;
      const res = await fetch(`/api/imports/csv?filename=${encodeURIComponent(file.name)}`, {
        method: "POST",
        headers: { "Content-Type": "text/csv", Accept: "application/json", ...idem.header(print) },
        credentials: "same-origin",
        body: file,
      });
      const body: unknown = await res.json().catch(() => null);
      if (!res.ok) {
        const err = isObj(body) && isObj(body.error) ? body.error : {};
        throw new ApiError({
          status: res.status,
          code: text(err.code) ?? "Internal",
          message: text(err.message) ?? "Something went wrong.",
          requestId: res.headers.get("x-request-id"),
        });
      }
      return body as ImportConnection;
    },
    meta: { silent: true },
    onSuccess: () => idem.done(),
    onError: (e) => {
      if (clientError(e)) idem.done();
    },
  });
}

export function useDiscoverImport(connectionId: string) {
  return useQuery({
    queryKey: queryKeys.imports.discover(connectionId),
    queryFn: async () =>
      normalizeDiscovery(await api.get<unknown>(`imports/connections/${connectionId}/discover`)),
    retry: false,
    staleTime: Infinity,
  });
}

export function useDryRunImport(connectionId: string) {
  return useMutation({
    mutationFn: async (v: RunOptions) =>
      normalizeDryRun(await api.post<unknown>(`imports/connections/${connectionId}/dry-run`, v)),
    meta: { silent: true },
  });
}

export function useStartImport(connectionId: string) {
  const qc = useQueryClient();
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: async (v: RunOptions & { sync?: boolean }) =>
      normalizeRun(
        await api.post<unknown>(
          `imports/connections/${connectionId}/run`,
          v,
          idem.header(JSON.stringify(v)),
        ),
      ),
    meta: { silent: true },
    onSuccess: () => {
      idem.done();
      void qc.invalidateQueries({ queryKey: queryKeys.imports.history });
    },
    onError: (e) => {
      if (clientError(e)) idem.done();
    },
  });
}

export function useCloseImportConnection(connectionId: string) {
  return useMutation({
    mutationFn: () => api.post<void>(`imports/connections/${connectionId}/close`),
    meta: { silent: true },
  });
}

/** Polls every 4 s while the run is queued or running. */
export function useImportRun(id: string | null) {
  return useQuery({
    queryKey: queryKeys.imports.run(id ?? ""),
    enabled: !!id,
    queryFn: async () => normalizeRun(await api.get<unknown>(`imports/runs/${id}`)),
    refetchInterval: (q) =>
      q.state.data?.state === "queued" || q.state.data?.state === "running" ? 4_000 : false,
  });
}

function useRunAction(id: string, action: "sync-now" | "sync-stop" | "resume") {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<unknown>(`imports/runs/${id}/${action}`),
    meta: { silent: true },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: queryKeys.imports.run(id) });
      void qc.invalidateQueries({ queryKey: queryKeys.imports.history });
    },
  });
}
export const useSyncNow = (id: string) => useRunAction(id, "sync-now");
export const useSyncStop = (id: string) => useRunAction(id, "sync-stop");
/** Carries on where a failed run stopped (202 with the run). */
export const useResumeImport = (id: string) => useRunAction(id, "resume");

/** Swap the stored key of a connection, e.g. after it was revoked mid-import. */
export function useUpdateImportCredentials(connectionId: string) {
  return useMutation({
    mutationFn: (credentials: Record<string, string>) =>
      api.post<{ credentials_hint?: string | null }>(
        `imports/connections/${connectionId}/credentials`,
        { credentials },
      ),
    meta: { silent: true },
  });
}

export function useImportFailures(runId: string, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: queryKeys.imports.failures(runId),
    enabled,
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }): Promise<ImportFailurePage> => {
      const r = await api.get<unknown>(`imports/runs/${runId}/failures`, {
        limit: 50,
        ...(pageParam ? { cursor: pageParam } : {}),
      });
      const o: Obj = isObj(r) ? r : {};
      return {
        failures: listOf<Obj>(o.failures).map((f) => ({
          id: String(f.id ?? ""),
          kind: text(f.kind) ?? "",
          external_id: String(f.external_id ?? ""),
          category: text(f.category) ?? "",
          last_error: text(f.last_error),
          attempts: int(f.attempts) ?? 0,
          last_failed_at: text(f.last_failed_at),
          status: text(f.status) ?? "open",
        })),
        next_cursor: text(o.next_cursor),
      };
    },
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

export function useImportChecks(runId: string, state: ImportCheckState) {
  return useInfiniteQuery({
    queryKey: queryKeys.imports.checks(runId, state),
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }): Promise<ImportCheckPage> => {
      const r = await api.get<ImportCheckPage>(`imports/runs/${runId}/checks`, {
        state,
        limit: 50,
        ...(pageParam ? { cursor: pageParam } : {}),
      });
      return { checks: r.checks ?? [], next_cursor: r.next_cursor ?? null };
    },
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

function useChecksAction(runId: string) {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: queryKeys.imports.run(runId) });
    void qc.invalidateQueries({ queryKey: queryKeys.imports.checks(runId) });
    void qc.invalidateQueries({ queryKey: queryKeys.migration.cutover(runId) });
    void qc.invalidateQueries({ queryKey: queryKeys.imports.history });
  };
}

export function useRecheckImport(runId: string) {
  const invalidate = useChecksAction(runId);
  return useMutation({
    mutationFn: () => api.post<ImportRecheckResult>(`imports/runs/${runId}/checks/recheck`),
    meta: { silent: true },
    onSuccess: invalidate,
  });
}

export function useSignOffImport(runId: string) {
  const invalidate = useChecksAction(runId);
  return useMutation({
    mutationFn: (body: { note?: string; accept_exceptions?: boolean }) =>
      api.post<unknown>(`imports/runs/${runId}/sign-off`, body).then(normalizeRun),
    meta: { silent: true },
    onSuccess: invalidate,
  });
}

export function useDismissImportFailure(runId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (failureId: string) =>
      api.post<unknown>(`imports/runs/${runId}/failures/${failureId}/dismiss`),
    meta: { silent: true },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: queryKeys.imports.failures(runId) });
      void qc.invalidateQueries({ queryKey: queryKeys.imports.run(runId) });
    },
  });
}

export function useImportHistory() {
  return useQuery({
    queryKey: queryKeys.imports.history,
    queryFn: async () =>
      listOf<unknown>(await api.get<unknown>("imports/history")).map(normalizeRun),
    staleTime: 10_000,
  });
}

const OUTCOMES: RuleOutcome[] = [
  "would_create",
  "draft_created",
  "already_exists",
  "cannot_convert",
  "no_room",
  "report_only",
];

/** Every total key is always present; fill any the server left out so the screen can rely on it. */
export function normalizeRuleReport(raw: unknown): RuleImportReport {
  const r: Obj = isObj(raw) ? raw : {};
  const totals = Object.fromEntries(OUTCOMES.map((o) => [o, 0])) as Record<RuleOutcome, number>;
  for (const [k, n] of Object.entries(numbers(r.totals))) {
    if ((OUTCOMES as string[]).includes(k)) totals[k as RuleOutcome] = n;
  }
  const lines = (v: unknown) => (Array.isArray(v) ? v.map(String).filter(Boolean) : []);
  return {
    preview: r.preview !== false,
    totals,
    sla_note: text(r.sla_note),
    source_total: int(r.source_total),
    items: listOf<Obj>(r.items).map((i) => ({
      kind: (text(i.kind) ?? "trigger") as RuleImportItem["kind"],
      source_id: String(i.source_id ?? ""),
      title: text(i.title) ?? "Untitled rule",
      outcome: ((OUTCOMES as string[]).includes(String(i.outcome))
        ? i.outcome
        : "cannot_convert") as RuleOutcome,
      name: text(i.name),
      active: i.active !== false,
      reasons: lines(i.reasons),
      notes: lines(i.notes),
      lines: lines(i.lines),
      hint: text(i.hint),
      can_replay: i.can_replay === true,
      compatibility: (["full", "review", "unsupported"] as string[]).includes(
        String(i.compatibility),
      )
        ? (i.compatibility as RuleCompatibility)
        : null,
      original: i.original ?? null,
    })),
  };
}

/**
 * Bring a Zendesk connection's rules over as Sandbox drafts. `preview: true` writes nothing;
 * `false` saves the drafts (always disabled). It is not part of an import run. The server's
 * message is shown as written, so the global toast stays quiet.
 */
export function useBringRulesOver(connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: async (preview: boolean) =>
      normalizeRuleReport(
        await api.post<unknown>(`imports/connections/${connectionId}/rules?preview=${preview}`),
      ),
    onSuccess: (report) => {
      if (!report.preview) void qc.invalidateQueries({ queryKey: ["sandbox"] });
    },
  });
}

/** Rules from a connection (Zendesk API or Freshdesk) or, with `file`, from a Zendesk JSON file. */
export type RuleSource =
  { connectionId: string } | { fileJson: string; fileSource?: "zendesk" | "intercom" };

export function useImportRules(source: RuleSource) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: async (preview: boolean) =>
      normalizeRuleReport(
        "connectionId" in source
          ? await api.post<unknown>(
              `imports/connections/${source.connectionId}/rules?preview=${preview}`,
            )
          : await api.post<unknown>(
              `imports/rule-files/${source.fileSource ?? "zendesk"}?preview=${preview}`,
              JSON.parse(source.fileJson),
            ),
      ),
    onSuccess: (report) => {
      if (!report.preview) void qc.invalidateQueries({ queryKey: ["sandbox"] });
    },
  });
}

/* ---------- Credentials and file lifecycle ---------- */

export function normalizeConnection(raw: unknown): ConnectionInfo {
  const r: Obj = isObj(raw) ? raw : {};
  const kind = text(r.credential_kind);
  return {
    id: String(r.id ?? ""),
    source: text(r.source) ?? "",
    label: text(r.label),
    state: text(r.state),
    credentials_hint: text(r.credentials_hint),
    credentials_stored: typeof r.credentials_stored === "boolean" ? r.credentials_stored : null,
    credentials_until: text(r.credentials_until),
    files_until: text(r.files_until),
    sync_warn_at: text(r.sync_warn_at),
    sync_extensions: int(r.sync_extensions) ?? 0,
    credential_kind:
      kind === "service_account" || kind === "agent" ? kind : kind ? "unknown" : null,
    credential_admin: r.credential_admin === true,
    permissions: listOf<Obj>(Array.isArray(r.permissions) ? r.permissions : [])
      .map((p) => ({ area: text(p.area) ?? "", readable: p.readable === true }))
      .filter((p) => p.area),
    credential_notes: strings(r.credential_notes),
  };
}

export function useImportConnection(id: string | null) {
  return useQuery({
    queryKey: queryKeys.imports.connection(id ?? ""),
    enabled: !!id,
    queryFn: async () => normalizeConnection(await api.get<unknown>(`imports/connections/${id}`)),
    retry: false,
  });
}

export function useExtendSync(connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      normalizeConnection(
        await api.post<unknown>(`imports/connections/${connectionId}/extend-sync`),
      ),
    meta: { silent: true },
    onSuccess: (c) => qc.setQueryData(queryKeys.imports.connection(connectionId), c),
  });
}

/* ---------- File uploads ---------- */

export function useStartUpload() {
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: async (v: {
      source: string;
      format: string;
      files: { name: string; size: number }[];
      /** Intercom: the workspace id, when the files don't say. */
      account?: string;
    }) =>
      normalizeUpload(
        await api.post<unknown>("imports/uploads", v, idem.header(JSON.stringify(v))),
      ),
    meta: { silent: true },
    onSuccess: () => idem.done(),
    onError: (e) => {
      if (clientError(e)) idem.done();
    },
  });
}

export function useCompleteUpload(id: string) {
  const [idem] = useState(createIdempotency);
  return useMutation({
    // `accept` lists the codes of problems the Admin chose to continue past. The key is tied to
    // the body, so the call that adds `accept` gets a new one.
    mutationFn: async (accept?: string[]): Promise<Upload> => {
      const body = accept && accept.length > 0 ? { accept } : undefined;
      return normalizeUpload(
        await api.post<unknown>(
          `imports/uploads/${id}/complete`,
          body,
          idem.header(`${id}:${body ? body.accept.join(",") : ""}`),
        ),
      );
    },
    meta: { silent: true },
    onSuccess: () => idem.done(),
    onError: (e) => {
      if (clientError(e)) idem.done();
    },
  });
}

export function useAbandonUpload() {
  return useMutation({
    mutationFn: (id: string) => api.delete<void>(`imports/uploads/${id}`),
    meta: { silent: true },
  });
}

/* ---------- Connect with the vendor's sign-in page (Help Scout, HubSpot, Zoho Desk) ---------- */

export interface ImportOAuthSource {
  source: string;
  label: string;
  available: boolean;
  reason: string | null;
}

/** Which sources can use sign-in. Doesn't change while the page is open. */
export function useImportOAuthSources() {
  return useQuery({
    queryKey: queryKeys.imports.oauth,
    queryFn: async (): Promise<ImportOAuthSource[]> =>
      listOf<Obj>(await api.get<unknown>("imports/oauth")).map((s) => ({
        source: String(s.source ?? ""),
        label: text(s.label) ?? String(s.source ?? ""),
        available: s.available === true,
        reason: text(s.reason),
      })),
    staleTime: Infinity,
    retry: false,
  });
}

/** Asks for the vendor's approval page; the caller sends the browser to `authorize_url`. */
export function useStartImportOAuth() {
  return useMutation({
    mutationFn: async (v: {
      source: string;
      connection_id?: string;
      settings?: Record<string, string | boolean>;
    }) => {
      const { source, ...body } = v;
      const r = await api.post<{ authorize_url?: string }>(`imports/oauth/${source}/start`, body);
      if (!r.authorize_url) throw new Error("No sign-in link was returned.");
      return r.authorize_url;
    },
    meta: { silent: true },
  });
}

/** Finishes a sign-in: the server saves the connection only if the signed-in member started it. */
export function useFinishImportOAuth() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { source: string; state: string; code: string; location?: string }) => {
      const { source, ...body } = v;
      const r = await api.post<{ result?: string; connection_id?: string | null }>(
        `imports/oauth/${source}/finish`,
        body,
      );
      return { result: r.result ?? "refused", connectionId: r.connection_id ?? null };
    },
    onSuccess: ({ result }) => {
      if (result === "connected") void qc.invalidateQueries({ queryKey: ["imports"] });
    },
    meta: { silent: true },
  });
}
