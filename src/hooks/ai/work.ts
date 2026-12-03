"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type {
  AiAction,
  AiActionFilters,
  AiActionPage,
  AiDraftResponse,
  AskConfirmResult,
  AskResponse,
  Briefing,
  DraftRejectReason,
} from "@/lib/api/ai-types";
import { api, qs } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";

/** AI buttons show their own message (`aiError`), so the global error toast stays off. */
const meta = { silent: true };

/* ---------- action log: Undo, Approve, Reject ---------- */

function pageOf(d: unknown): AiActionPage {
  const o = (d ?? {}) as Partial<AiActionPage> & { actions?: AiAction[] };
  return { items: o.items ?? o.actions ?? [], next_cursor: o.next_cursor ?? null };
}

export function useAiActions(filters: AiActionFilters, enabled = true) {
  return useInfiniteQuery({
    enabled,
    queryKey: queryKeys.ai.actions(filters),
    initialPageParam: "",
    queryFn: async ({ pageParam }) =>
      pageOf(await api.get<unknown>("ai/actions", { ...filters, cursor: pageParam, limit: 30 })),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: 30_000,
  });
}

/** Link for the CSV export button: fetch it with `downloadFile("ai/actions/export.csv", ...)`. */
export const AI_ACTIONS_EXPORT = "ai/actions/export.csv";
export const aiActionsExportQuery = (f: AiActionFilters) => qs({ ...f });

function useSettleActions() {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: ["ai", "actions"] });
    qc.invalidateQueries({ queryKey: queryKeys.tickets.all });
  };
}

export function useUndoAction() {
  const settle = useSettleActions();
  return useMutation({
    meta,
    mutationFn: (id: string) => api.post<AiAction>(`ai/actions/${encodeURIComponent(id)}/undo`),
    onSuccess: settle,
  });
}

export function useApproveAction() {
  const settle = useSettleActions();
  return useMutation({
    meta,
    mutationFn: (v: { id: string; text?: string }) =>
      api.post<AiAction>(
        `ai/actions/${encodeURIComponent(v.id)}/approve`,
        v.text ? { text: v.text } : {},
      ),
    onSuccess: settle,
  });
}

export function useRejectAction() {
  const settle = useSettleActions();
  return useMutation({
    meta,
    mutationFn: (v: { id: string; reason?: string }) =>
      api.post<AiAction>(
        `ai/actions/${encodeURIComponent(v.id)}/reject`,
        v.reason ? { reason: v.reason } : {},
      ),
    onSuccess: settle,
  });
}

/* ---------- drafts ahead ---------- */

const t = (id: string) => `tickets/${encodeURIComponent(id)}`;

/** The reply the AI prepared in advance. Reading it never needs Cevanos. */
export function useAiDraft(ticketId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.draft(ticketId),
    queryFn: () => api.get<AiDraftResponse>(`${t(ticketId)}/ai-draft`),
    refetchInterval: 30_000,
  });
}

export function useRejectDraft(ticketId: string) {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: { draftId: string; reason: DraftRejectReason; note?: string }) =>
      api.post<void>(`${t(ticketId)}/ai-draft/${encodeURIComponent(v.draftId)}/reject`, {
        reason: v.reason,
        note: v.note || undefined,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.ai.draft(ticketId) }),
  });
}

export function useRefreshDraft(ticketId: string) {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: () => api.post<{ job_id: string }>(`${t(ticketId)}/ai-draft/refresh`),
    // The draft is made in the background: look again a few seconds later.
    onSuccess: () => {
      for (const ms of [3000, 8000, 20000]) {
        setTimeout(() => qc.invalidateQueries({ queryKey: queryKeys.ai.draft(ticketId) }), ms);
      }
    },
  });
}

/* ---------- cross-language ---------- */

export function useAiDuplicateCheck(ticketId: string) {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: () => api.post<void>(`${t(ticketId)}/possible-duplicates/ai-check`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["ticket-differentiators", ticketId] });
      for (const ms of [4000, 12000]) {
        setTimeout(
          () => qc.invalidateQueries({ queryKey: ["ticket-differentiators", ticketId] }),
          ms,
        );
      }
    },
  });
}

export function useTranslateMessage(ticketId: string) {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: { messageId: string; to?: string }) =>
      api.post<{ language: string; text: string; from?: string | null }>(
        `messages/${encodeURIComponent(v.messageId)}/translate`,
        v.to ? { to: v.to } : {},
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.tickets.detail(ticketId) }),
  });
}

/* ---------- briefing ---------- */

export function useBriefing(teamId?: string, enabled = true) {
  return useInfiniteQuery({
    enabled,
    queryKey: queryKeys.ai.briefing({ teamId }),
    initialPageParam: "",
    queryFn: ({ pageParam }) =>
      api.get<Briefing>("briefing", { team_id: teamId, cursor: pageParam }),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: 60_000,
  });
}

/* ---------- ask or tell ---------- */

export function useAsk() {
  return useMutation({
    meta,
    mutationFn: (text: string) => api.post<AskResponse>("ask", { text }),
  });
}

export function useConfirmAsk() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (proposalId: string) =>
      api.post<AskConfirmResult>(`ask/${encodeURIComponent(proposalId)}/confirm`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.tickets.all });
      qc.invalidateQueries({ queryKey: ["ai", "actions"] });
    },
  });
}

/** Run a briefing button: it names the method and path to call. */
export function useRunBriefingAction() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (a: { method: string; path: string }) => {
      const path = a.path.replace(/^\/?(api\/)?(v1\/)?/, "");
      const m = a.method.toUpperCase();
      if (m === "DELETE") return api.delete<unknown>(path);
      if (m === "PUT") return api.put<unknown>(path);
      if (m === "PATCH") return api.patch<unknown>(path).then((r) => r.data);
      return api.post<unknown>(path);
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["ai"] });
      qc.invalidateQueries({ queryKey: queryKeys.tickets.all });
    },
  });
}
