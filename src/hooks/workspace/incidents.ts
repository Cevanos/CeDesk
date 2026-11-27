"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, api } from "@/lib/api/client";
import type {
  Incident,
  IncidentDetail,
  IncidentList,
  IncidentResolveResult,
  IncidentSettings,
  IncidentState,
  IncidentUpdatePreview,
  IncidentUpdateResult,
} from "@/lib/api/differentiator-types";
import { queryKeys } from "@/lib/api/query-keys";

const retry = (n: number, e: unknown) =>
  !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 1;

/** One page set per state tab. */
export function useIncidents(state: IncidentState, enabled = true) {
  return useInfiniteQuery({
    queryKey: queryKeys.incidents.list(state),
    enabled,
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      api.get<IncidentList>("incidents", { state, cursor: pageParam, limit: 50 }),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    retry,
  });
}

/** Count for the "Suggested" badge on the menu entry. Polls gently. */
export function useSuggestedCount(enabled: boolean) {
  return useQuery({
    queryKey: [...queryKeys.incidents.list("suggested"), "count"] as const,
    enabled,
    queryFn: async () => {
      const r = await api.get<IncidentList>("incidents", { state: "suggested", limit: 100 });
      return r.incidents.length;
    },
    retry: false,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    staleTime: 30_000,
  });
}

export function useIncident(id: string) {
  return useQuery({
    queryKey: queryKeys.incidents.detail(id),
    queryFn: () => api.get<IncidentDetail>(`incidents/${encodeURIComponent(id)}`),
    retry,
  });
}

function useInvalidate() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: queryKeys.incidents.all });
}

export function useCreateIncident() {
  const done = useInvalidate();
  return useMutation({
    meta: { silent: true },
    mutationFn: (body: {
      title: string;
      ticket_ids?: string[];
      owner_id?: string;
      team_id?: string;
      kind?: "topic" | "tag";
      value?: string;
    }) => api.post<Incident>("incidents", body),
    onSuccess: done,
  });
}

export function usePatchIncident(id: string) {
  const done = useInvalidate();
  return useMutation({
    meta: { silent: true },
    mutationFn: (
      body: Partial<{
        state: IncidentState;
        title: string;
        owner_id: string | null;
        team_id: string | null;
      }>,
    ) => api.patch<Incident>(`incidents/${encodeURIComponent(id)}`, body).then((r) => r.data),
    onSuccess: done,
  });
}

export function useAddIncidentTickets(id: string) {
  const done = useInvalidate();
  return useMutation({
    meta: { silent: true },
    mutationFn: (ticket_ids: string[]) =>
      api.post<unknown>(`incidents/${encodeURIComponent(id)}/tickets`, { ticket_ids }),
    onSuccess: done,
  });
}

export function useRemoveIncidentTicket(id: string) {
  const done = useInvalidate();
  return useMutation({
    meta: { silent: true },
    mutationFn: (ticketId: string) =>
      api.delete<void>(
        `incidents/${encodeURIComponent(id)}/tickets/${encodeURIComponent(ticketId)}`,
      ),
    onSuccess: done,
  });
}

/** Without `confirm` it only counts; with `confirm: true` it sends. */
export function useIncidentUpdate(id: string) {
  const done = useInvalidate();
  return useMutation({
    meta: { silent: true },
    mutationFn: (v: { text: string; confirm?: boolean }) =>
      api.post<IncidentUpdatePreview | IncidentUpdateResult>(
        `incidents/${encodeURIComponent(id)}/update`,
        v.confirm ? { text: v.text, confirm: true } : { text: v.text },
      ),
    onSuccess: (_d, v) => {
      if (v.confirm) done();
    },
  });
}

export function useResolveIncident(id: string) {
  const qc = useQueryClient();
  const done = useInvalidate();
  return useMutation({
    meta: { silent: true },
    mutationFn: (body: { resolve_tickets: boolean; final_update?: string }) =>
      api.post<IncidentResolveResult>(`incidents/${encodeURIComponent(id)}/resolve`, body),
    onSuccess: () => {
      done();
      qc.invalidateQueries({ queryKey: queryKeys.tickets.lists });
      qc.invalidateQueries({ queryKey: ["ticket-context"] });
    },
  });
}

export function useIncidentSettings() {
  return useQuery({
    queryKey: queryKeys.incidents.settings,
    queryFn: () => api.get<IncidentSettings>("incident-settings"),
    retry,
    staleTime: 60_000,
  });
}

export function useSaveIncidentSettings() {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (body: IncidentSettings) => api.put<IncidentSettings>("incident-settings", body),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.incidents.settings }),
  });
}

/** `GET /tickets/{id}/incident`: the banner on a ticket. */
export function useTicketIncident(ticketId: string) {
  return useQuery({
    queryKey: queryKeys.incidents.forTicket(ticketId),
    queryFn: () =>
      api.get<{ incident: { id: string; name?: string | null } | null }>(
        `tickets/${encodeURIComponent(ticketId)}/incident`,
      ),
    retry,
    staleTime: 30_000,
  });
}
