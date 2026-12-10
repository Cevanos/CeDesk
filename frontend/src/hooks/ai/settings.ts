"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type {
  AiGuardrails,
  AiHealth,
  AiOff,
  AiOutcomeRow,
  AiSettings,
  AiUsage,
  AutonomyKind,
  AutonomyLevel,
  AutonomyLimits,
  AutonomyRow,
  LearningExample,
  Simulation,
} from "@/lib/api/ai-types";
import { api, listOf, request } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";

/** Every AI settings call can fail with the codes in `aiError`; the views show them, so stay quiet. */
const meta = { silent: true };

export function useAiOff() {
  return useQuery({ queryKey: queryKeys.ai.off, queryFn: () => api.get<AiOff>("ai/off") });
}

export function useSetAiOff() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: { off: boolean; reason?: string }) => api.put<AiOff>("ai/off", v),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.ai.all });
      qc.invalidateQueries({ queryKey: queryKeys.me });
    },
  });
}

export type UsageRange = { from?: string; to?: string };

export function useAiUsage(range: UsageRange) {
  return useQuery({
    queryKey: queryKeys.ai.usage(range),
    queryFn: async (): Promise<AiUsage> => {
      const d = await api.get<
        Partial<AiUsage> & { days?: AiUsage["rows"]; items?: AiUsage["rows"] }
      >("ai/usage", range);
      return { ...d, rows: d.rows ?? d.days ?? d.items ?? [] };
    },
  });
}

export function useAiSettings() {
  return useQuery({
    queryKey: queryKeys.ai.settings,
    queryFn: () => api.get<AiSettings>("ai/settings"),
  });
}

export function useSaveAiSettings() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: Partial<AiSettings>) => api.put<AiSettings>("ai/settings", v),
    onSuccess: (d) => {
      qc.setQueryData(queryKeys.ai.settings, d);
      qc.invalidateQueries({ queryKey: ["ai", "usage"] });
      qc.invalidateQueries({ queryKey: queryKeys.me });
    },
  });
}

export function useAiGuardrails() {
  return useQuery({
    queryKey: queryKeys.ai.guardrails,
    queryFn: () => api.get<AiGuardrails>("ai/guardrails"),
  });
}

export function useSaveGuardrails() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: Partial<AiGuardrails>) => api.put<AiGuardrails>("ai/guardrails", v),
    onSuccess: (d) => qc.setQueryData(queryKeys.ai.guardrails, d),
  });
}

export function useAiHealth() {
  return useQuery({
    queryKey: queryKeys.ai.health,
    queryFn: () => api.get<AiHealth>("ai/health"),
    refetchInterval: 60_000,
  });
}

/* ---------- autonomy ---------- */

export function useAutonomy() {
  return useQuery({
    queryKey: queryKeys.ai.autonomy,
    queryFn: () => api.get<unknown>("ai/autonomy"),
    select: (d) => listOf<AutonomyRow>(d),
  });
}

/** Save one kind. The row's `etag` goes in `If-Match`; a 409 then means "changed elsewhere, reload". */
export function useSaveAutonomy() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (v: {
      kind: AutonomyKind;
      level: AutonomyLevel;
      limits: AutonomyLimits;
      etag: string;
    }) =>
      request<AutonomyRow>(`ai/autonomy/${encodeURIComponent(v.kind)}`, {
        method: "PUT",
        body: { level: v.level, limits: v.limits },
        headers: { "If-Match": v.etag },
      }).then((r) => r.data),
    onSettled: () => qc.invalidateQueries({ queryKey: queryKeys.ai.autonomy }),
  });
}

export interface OutcomeQuery {
  from?: string;
  to?: string;
  group_by: "kind" | "team";
}

export function useAiOutcomes(p: OutcomeQuery) {
  return useQuery({
    queryKey: queryKeys.ai.outcomes(p),
    queryFn: () => api.get<unknown>("ai/outcomes", { ...p }),
    select: (d) => listOf<AiOutcomeRow>(d),
  });
}

/* ---------- simulation ---------- */

export function useStartSimulation() {
  return useMutation({
    meta,
    mutationFn: (v: {
      settings: Partial<Record<AutonomyKind, { level: AutonomyLevel; limits?: AutonomyLimits }>>;
      days: number;
    }) => api.post<{ id: string }>("ai/autonomy/simulate", v),
  });
}

const RUNNING = ["queued", "running", "pending"];

/** Polls every 2 s while the test runs. */
export function useSimulation(id: string | null) {
  return useQuery({
    enabled: !!id,
    queryKey: queryKeys.ai.simulation(id ?? ""),
    queryFn: () => api.get<Simulation>(`ai/simulations/${encodeURIComponent(id ?? "")}`),
    refetchInterval: (q) => (RUNNING.includes(q.state.data?.state ?? "running") ? 2000 : false),
  });
}

export function useCancelSimulation() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (id: string) => api.post<void>(`ai/simulations/${encodeURIComponent(id)}/cancel`),
    onSuccess: (_d, id) => qc.invalidateQueries({ queryKey: queryKeys.ai.simulation(id) }),
  });
}

/* ---------- learning, team language ---------- */

export function useLearningExamples(enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.ai.learning,
    queryFn: () => api.get<unknown>("ai/learning/examples"),
    select: (d) => listOf<LearningExample>(d),
  });
}

export function useDeleteLearningExample() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (id: string) => api.delete<void>(`ai/learning/examples/${encodeURIComponent(id)}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.ai.learning }),
  });
}

export function useTeamLanguage() {
  return useQuery({
    queryKey: queryKeys.ai.teamLanguage,
    queryFn: () => api.get<{ language: string }>("ai/team-language"),
  });
}

export function useSaveTeamLanguage() {
  const qc = useQueryClient();
  return useMutation({
    meta,
    mutationFn: (language: string) =>
      api.put<{ language: string }>("ai/team-language", { language }),
    onSuccess: (d) => qc.setQueryData(queryKeys.ai.teamLanguage, d),
  });
}
