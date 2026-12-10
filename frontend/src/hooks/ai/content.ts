"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type {
  AiEditSuggestion,
  AiMappingSuggestions,
  AiSummarySettings,
  AiWeeklySummary,
  HandoverInsights,
  HelpGap,
  RuleFromText,
  SearchMiss,
  VoteReason,
} from "@/lib/api/ai-types";
import { ApiError, api, listOf } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";

const meta = { silent: true };

/* ---------- rules in plain words ---------- */

/** Nothing is saved by this call: the caller opens the rule in the editor, pre-filled. */
export function useRuleFromText() {
  return useMutation({
    meta,
    mutationFn: (v: { text: string; event?: string; include_resolved?: boolean }) =>
      api.post<RuleFromText>("rules/from-text", v),
  });
}

/* ---------- weekly AI summary ---------- */

/** 404 means "no summary for that week": resolve to null instead of an error. */
export function useAiSummary(week: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.summary(week),
    retry: false,
    queryFn: async (): Promise<AiWeeklySummary | null> => {
      try {
        return await api.get<AiWeeklySummary>("reports/ai-summary", { week: week || undefined });
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) return null;
        throw e;
      }
    },
  });
}

export function useRegenerateAiSummary() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: () => api.post<void>("reports/ai-summary/regenerate"),
    onSuccess: () => {
      for (const ms of [3000, 10000, 25000]) {
        setTimeout(() => qc.invalidateQueries({ queryKey: ["ai", "weekly-summary"] }), ms);
      }
    },
  });
}

export function useAiSummarySettings(enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.summarySettings,
    queryFn: () => api.get<AiSummarySettings>("reports/ai-summary/settings"),
  });
}

export function useSaveAiSummarySettings() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: AiSummarySettings) =>
      api.put<AiSummarySettings>("reports/ai-summary/settings", v),
    onSuccess: (d) => qc.setQueryData(queryKeys.ai.summarySettings, d),
  });
}

/* ---------- import mapping ---------- */

export function useAiSuggestMapping(connectionId: string) {
  return useMutation({
    meta,
    mutationFn: () =>
      api.post<AiMappingSuggestions>(
        `imports/connections/${encodeURIComponent(connectionId)}/ai-suggest`,
      ),
  });
}

/* ---------- help center gaps ---------- */

export function useSearchMisses(range: { from?: string; to?: string }) {
  return useQuery({
    queryKey: queryKeys.ai.searchMisses(range),
    queryFn: () => api.get<unknown>("help-center/search-misses", range),
    select: (d) => listOf<SearchMiss>(d),
  });
}

export function useVoteReasons(articleId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.voteReasons(articleId),
    queryFn: () => api.get<unknown>(`articles/${encodeURIComponent(articleId)}/vote-reasons`),
    select: (d) => listOf<VoteReason>(d),
  });
}

export function useHelpGaps(state: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.gaps(state),
    queryFn: () => api.get<unknown>("help-center/gaps", { state: state || undefined }),
    select: (d) => listOf<HelpGap>(d),
  });
}

export function useDraftArticleFromGap() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (id: string) =>
      api.post<{ id: string }>(`help-center/gaps/${encodeURIComponent(id)}/draft-article`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["ai", "help-gaps"] });
      qc.invalidateQueries({ queryKey: ["help-center"] });
    },
  });
}

export function useDismissGap() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (id: string) =>
      api.post<void>(`help-center/gaps/${encodeURIComponent(id)}/dismiss`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["ai", "help-gaps"] }),
  });
}

/** 404 means "no suggestion": resolves to null. Never applied automatically. */
export function useEditSuggestion(articleId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.editSuggestion(articleId),
    retry: false,
    queryFn: async (): Promise<AiEditSuggestion | null> => {
      try {
        return await api.get<AiEditSuggestion>(
          `articles/${encodeURIComponent(articleId)}/ai-edit-suggestion`,
        );
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) return null;
        throw e;
      }
    },
  });
}

/* ---------- handover insights ---------- */

export function useHandoverInsights(week: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.handover(week),
    queryFn: async (): Promise<HandoverInsights> => {
      const d = await api.get<Partial<HandoverInsights> | unknown[]>("ai/handover-insights", {
        week: week || undefined,
      });
      if (Array.isArray(d)) return { items: d as HandoverInsights["items"] };
      return { ...d, items: d.items ?? [] };
    },
  });
}

export function useSendInsight() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (id: string) =>
      api.post<{ cevanos_suggestion_id: string }>(
        `ai/handover-insights/${encodeURIComponent(id)}/send`,
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["ai", "handover"] }),
  });
}

export function useDismissInsight() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (id: string) =>
      api.post<void>(`ai/handover-insights/${encodeURIComponent(id)}/dismiss`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["ai", "handover"] }),
  });
}
