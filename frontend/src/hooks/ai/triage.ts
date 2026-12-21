"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, listOf } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type {
  AgentSuggestions,
  Backfill,
  BackfillEstimate,
  BackfillRange,
  BulkUndoInput,
  BulkUndoResult,
  TicketTriage,
  TriageAccuracy,
  TriageFeedbackInput,
  TriageIntent,
  TriageIntentInput,
  RuleSuggestion,
  SimilarTickets,
  SuggestedMacro,
  TriageSettingsPatch,
  TriageSettingsResponse,
  TriageStats,
} from "@/lib/api/triage-types";

/** The views show their own messages (`aiError`, `ApiError.userMessage`), so stay quiet. */
const meta = { silent: true };

/* ---------- settings tab ---------- */

export function useTriageSettings() {
  return useQuery({
    queryKey: queryKeys.ai.triageSettings,
    queryFn: () => api.get<TriageSettingsResponse>("ai/triage/settings"),
  });
}

/** Send only the keys that changed. 409: needs a Cevanos connection. 422: out of range. */
export function useSaveTriageSettings() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (patch: TriageSettingsPatch) =>
      api.put<TriageSettingsResponse>("ai/triage/settings", patch),
    onSuccess: (data) => {
      qc.setQueryData(queryKeys.ai.triageSettings, data);
      // The mode decides what tickets show.
      qc.invalidateQueries({ queryKey: queryKeys.tickets.all });
    },
  });
}

export function useTriageStats(days: number) {
  return useQuery({
    queryKey: queryKeys.ai.triageStats(days),
    queryFn: () => api.get<TriageStats>("ai/triage/stats", { days }),
  });
}

/* ---------- intents ---------- */

export function useTriageIntents(enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.triageIntents,
    queryFn: async () => listOf<TriageIntent>(await api.get<unknown>("triage/intents")),
    staleTime: 60_000,
  });
}

function useIntentSettle() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: queryKeys.ai.triageIntents });
}

export function useCreateIntent() {
  const settle = useIntentSettle();
  return useMutation({
    meta,
    mutationFn: (v: TriageIntentInput) => api.post<TriageIntent>("triage/intents", v),
    onSuccess: settle,
  });
}

export function useUpdateIntent() {
  const settle = useIntentSettle();
  return useMutation({
    meta,
    mutationFn: ({ id, ...patch }: Partial<TriageIntentInput> & { id: string }) =>
      api
        .patch<TriageIntent>(`triage/intents/${encodeURIComponent(id)}`, patch)
        .then((r) => r.data),
    onSuccess: settle,
  });
}

/** `deleted: false` means tickets use the intent, so it was made inactive instead. */
export function useDeleteIntent() {
  const settle = useIntentSettle();
  return useMutation({
    meta,
    mutationFn: (id: string) =>
      api.delete<{ deleted: boolean }>(`triage/intents/${encodeURIComponent(id)}`),
    onSuccess: settle,
  });
}

/* ---------- ticket card ---------- */

const t = (id: string) => `tickets/${encodeURIComponent(id)}`;

/**
 * One ticket's triage. While a run is pending it checks again every few seconds; the live
 * stream's `ticket.updated` (changes: ["triage"]) refreshes it too, through the `["tickets"]` key.
 */
export function useTicketTriage(ticketId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.tickets.triage(ticketId),
    queryFn: () => api.get<TicketTriage>(`${t(ticketId)}/triage`),
    refetchInterval: (q) => (q.state.data?.state === "pending" ? 4_000 : false),
  });
}

/** Re-triage. 202 starts a run; 409 says why not; 429 means wait a minute. */
export function useRetriage(ticketId: string) {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: () => api.post<{ job_id: string }>(`${t(ticketId)}/triage`),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.tickets.triage(ticketId) }),
  });
}

export function useTriageFeedback(ticketId: string) {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: TriageFeedbackInput) => api.post<unknown>(`${t(ticketId)}/triage/feedback`, v),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.tickets.triage(ticketId) });
      // A correction can change the ticket itself.
      qc.invalidateQueries({ queryKey: queryKeys.tickets.detail(ticketId) });
      qc.invalidateQueries({ queryKey: queryKeys.tickets.lists });
    },
  });
}

/* ---------- Phase 2: people's own actions ---------- */

/** These routes return no body: refetch the ticket, its card and the messages afterwards. */
function useSettleTicket() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: queryKeys.tickets.all });
}

export function useClearEscalation(ticketId: string) {
  const settle = useSettleTicket();
  return useMutation({
    meta,
    mutationFn: () => api.post<unknown>(`${t(ticketId)}/escalation/clear`),
    onSettled: settle,
  });
}

export function useMarkSpam(ticketId: string) {
  const settle = useSettleTicket();
  return useMutation({
    meta,
    mutationFn: () => api.post<unknown>(`${t(ticketId)}/spam`),
    onSettled: settle,
  });
}

export function useNotSpam(ticketId: string) {
  const settle = useSettleTicket();
  return useMutation({
    meta,
    mutationFn: () => api.delete<unknown>(`${t(ticketId)}/spam`),
    onSettled: settle,
  });
}

/** Removes the words for good. 409: nothing of that kind was found. */
export function useRedact() {
  const settle = useSettleTicket();
  return useMutation({
    meta,
    mutationFn: ({ messageId, kind }: { messageId: string; kind: string }) =>
      api.post<{ replaced: number }>(`messages/${encodeURIComponent(messageId)}/redact`, { kind }),
    onSettled: settle,
  });
}

/* ---------- Phase 2: reports ---------- */

export function useTriageAccuracy(days: number, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.triageAccuracy(days),
    queryFn: () => api.get<TriageAccuracy>("ai/triage/accuracy", { days }),
    retry: false,
  });
}

/** Preview with `confirm` unset; the same body with `confirm: true` does it. */
export function useBulkUndo() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: BulkUndoInput) => api.post<BulkUndoResult>("ai/triage/undo-bulk", v),
    onSuccess: (r) => {
      if (r.confirmed) qc.invalidateQueries({ queryKey: queryKeys.tickets.all });
    },
  });
}

/* ---------- Phase 3: next steps ---------- */

/** Only when the panel is open: with the index on, each call is one Cevanos request. */
export function useSimilarTickets(ticketId: string, enabled: boolean) {
  return useQuery({
    enabled,
    queryKey: queryKeys.tickets.similar(ticketId),
    queryFn: () => api.get<SimilarTickets>(`${t(ticketId)}/similar`),
    staleTime: 60_000,
  });
}

/** Macro picks outside the card. Works without a triage run when the ticket has an AI intent. */
export function useMacroSuggestions(ticketId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: [...queryKeys.tickets.triage(ticketId), "macro-suggestions"] as const,
    queryFn: () => api.get<{ macros: SuggestedMacro[] }>(`${t(ticketId)}/macro-suggestions`),
  });
}

/** 403 for people who may not assign others: only call it for those who can. */
export function useAgentSuggestions(ticketId: string, enabled: boolean) {
  return useQuery({
    enabled,
    queryKey: queryKeys.tickets.agentSuggestions(ticketId),
    queryFn: () => api.get<AgentSuggestions>(`${t(ticketId)}/agent-suggestions`),
    staleTime: 60_000,
    retry: false,
  });
}

/* ---------- Phase 3: suggested rules ---------- */

export function useRuleSuggestions(enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.ruleSuggestions,
    queryFn: async () => listOf<RuleSuggestion>(await api.get<unknown>("rules/suggestions")),
    retry: false,
  });
}

/** 201 with the new rule. 409: someone else got there first; 404: it is gone. */
export function useAcceptRuleSuggestion() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      api.post<{ rule_id: string; name: string; enabled: boolean }>(
        `rules/suggestions/${encodeURIComponent(id)}/accept`,
        { enabled },
      ),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: queryKeys.ai.ruleSuggestions });
      qc.invalidateQueries({ queryKey: queryKeys.rules.all });
    },
  });
}

export function useDismissRuleSuggestion() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (id: string) =>
      api.post<unknown>(`rules/suggestions/${encodeURIComponent(id)}/dismiss`),
    onSettled: () => qc.invalidateQueries({ queryKey: queryKeys.ai.ruleSuggestions }),
  });
}

/* ---------- Phase 3: backfill ---------- */

export function useBackfills(enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.triageBackfill,
    queryFn: async () => listOf<Backfill>(await api.get<unknown>("ai/triage/backfill")),
    // While one is running, look again every 30 seconds.
    refetchInterval: (q) => (q.state.data?.some((b) => b.state === "running") ? 30_000 : false),
    retry: false,
  });
}

export function useBackfillEstimate() {
  return useMutation({
    meta,
    mutationFn: (v: BackfillRange) => api.post<BackfillEstimate>("ai/triage/backfill/estimate", v),
  });
}

function useBackfillSettle() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: queryKeys.ai.triageBackfill });
}

export function useStartBackfill() {
  const settle = useBackfillSettle();
  return useMutation({
    meta,
    mutationFn: (v: BackfillRange) =>
      api.post<Backfill>("ai/triage/backfill", { ...v, confirm: true }),
    onSettled: settle,
  });
}

export function useStopBackfill() {
  const settle = useBackfillSettle();
  return useMutation({
    meta,
    mutationFn: (id: string) => api.delete<unknown>(`ai/triage/backfill/${encodeURIComponent(id)}`),
    onSettled: settle,
  });
}

export function useResumeBackfill() {
  const settle = useBackfillSettle();
  return useMutation({
    meta,
    mutationFn: (id: string) =>
      api.post<unknown>(`ai/triage/backfill/${encodeURIComponent(id)}/resume`),
    onSettled: settle,
  });
}
