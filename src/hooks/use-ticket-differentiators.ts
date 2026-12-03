"use client";

/** Ticket-page hooks for the differentiators: side panel context, duplicates, issue, AI proposals. */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, api, listOf } from "@/lib/api/client";
import type {
  Issue,
  PossibleDuplicates,
  Proposal,
  TicketContext,
} from "@/lib/api/differentiator-types";
import { queryKeys } from "@/lib/api/query-keys";
import type { Ticket } from "@/lib/api/types";

const t = (id: string) => `tickets/${encodeURIComponent(id)}`;
const retry = (n: number, e: unknown) =>
  !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 2;

const num = (v: unknown) => (typeof v === "number" ? v : Number(v) || 0);

/** Re-reads the ticket, its side panel and every extra card. Call after any action on the ticket. */
export function useRefreshTicket(ticketId: string) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: queryKeys.context(ticketId) });
    qc.invalidateQueries({ queryKey: queryKeys.tickets.detail(ticketId) });
    qc.invalidateQueries({ queryKey: ["ticket-extras", ticketId] });
    qc.invalidateQueries({ queryKey: ["ticket-differentiators", ticketId] });
  };
}

/* ---------- #2 side panel ---------- */

export function useTicketContext(ticketId: string) {
  return useQuery({
    queryKey: queryKeys.context(ticketId),
    queryFn: async (): Promise<TicketContext> => {
      const o = (await api.get<Partial<TicketContext> | null>(`${t(ticketId)}/context`)) ?? {};
      return {
        needs: Array.isArray(o.needs) ? o.needs : [],
        customer: o.customer ?? null,
        other_open_tickets: Array.isArray(o.other_open_tickets) ? o.other_open_tickets : [],
        waiting_since: o.waiting_since ?? null,
        open_tasks: num(o.open_tasks),
        overdue_tasks: num(o.overdue_tasks),
        waiting_approvals: num(o.waiting_approvals),
        ai_proposals: num(o.ai_proposals),
        open_children: num(o.open_children),
        incident: o.incident ?? null,
        possible_duplicates: num(o.possible_duplicates),
      };
    },
    retry,
    staleTime: 15_000,
  });
}

/* ---------- #1 duplicates, undo merge, issue ---------- */

const dKey = (ticketId: string, what: string, ...rest: unknown[]) =>
  ["ticket-differentiators", ticketId, what, ...rest] as const;

export function usePossibleDuplicates(ticketId: string) {
  return useQuery({
    queryKey: dKey(ticketId, "duplicates"),
    queryFn: async (): Promise<PossibleDuplicates> => {
      const o = await api.get<Partial<PossibleDuplicates> | null>(
        `${t(ticketId)}/possible-duplicates`,
      );
      return {
        window_days: o?.window_days ?? 7,
        suggestions: (o?.suggestions ?? []).map((s) => ({ ...s, reasons: s.reasons ?? [] })),
        ai_state: o?.ai_state ?? null,
        ai_reason: o?.ai_reason ?? null,
        ai_pending: o?.ai_pending === true,
      };
    },
    retry,
    staleTime: 15_000,
    // The AI check runs in the background: look again while it is pending.
    refetchInterval: (q) => (q.state.data?.ai_pending ? 4_000 : false),
  });
}

export function useDismissDuplicate(ticketId: string) {
  const refresh = useRefreshTicket(ticketId);
  return useMutation({
    meta: { silent: true },
    mutationFn: (otherId: string) =>
      api.post<void>(`${t(ticketId)}/possible-duplicates/${encodeURIComponent(otherId)}/dismiss`),
    onSuccess: refresh,
  });
}

/** Merge a suggested ticket into this one: `POST /tickets/{other}/merge {into: this}`. */
export function useMergeDuplicate(ticketId: string) {
  const refresh = useRefreshTicket(ticketId);
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (otherId: string) =>
      api.post<unknown>(`${t(otherId)}/merge`, { into: ticketId, into_id: ticketId }),
    onSuccess: () => {
      refresh();
      qc.invalidateQueries({ queryKey: queryKeys.tickets.lists });
    },
  });
}

/** Undo a merge. Called on the SOURCE ticket; the answer is the ticket. */
export function useUnmerge() {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (sourceId: string) => api.post<Ticket>(`${t(sourceId)}/unmerge`),
    onSuccess: (_d, sourceId) => {
      qc.invalidateQueries({ queryKey: queryKeys.tickets.lists });
      qc.invalidateQueries({ queryKey: queryKeys.tickets.detail(sourceId) });
      qc.invalidateQueries({ queryKey: ["ticket-extras"] });
      qc.invalidateQueries({ queryKey: ["ticket-differentiators"] });
      qc.invalidateQueries({ queryKey: ["ticket-context"] });
    },
  });
}

export function useIssue(ticketId: string, enabled = true) {
  return useInfiniteQuery({
    queryKey: dKey(ticketId, "issue"),
    enabled,
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      api.get<Issue>(`${t(ticketId)}/issue`, { limit: 50, cursor: pageParam }),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    retry,
  });
}

export function useChangeIssueOwner(ticketId: string) {
  const refresh = useRefreshTicket(ticketId);
  return useMutation({
    meta: { silent: true },
    mutationFn: (assigneeId: string | null) =>
      api.put<Issue>(`${t(ticketId)}/issue/owner`, { assignee_id: assigneeId }),
    onSuccess: refresh,
  });
}

/* ---------- #8 AI proposals ---------- */

export function useProposals(ticketId: string) {
  return useQuery({
    queryKey: dKey(ticketId, "proposals"),
    queryFn: async () =>
      listOf<Proposal>(await api.get<unknown>(`${t(ticketId)}/proposals`)).filter((p) => p?.id),
    retry,
    staleTime: 10_000,
  });
}

export function useDecideProposal(ticketId: string) {
  const refresh = useRefreshTicket(ticketId);
  return useMutation({
    meta: { silent: true },
    mutationFn: (v: { id: string; action: "approve" | "reject"; text?: string; reason?: string }) =>
      api.post<unknown>(
        `proposals/${encodeURIComponent(v.id)}/${v.action}`,
        v.action === "approve"
          ? v.text !== undefined
            ? { text: v.text }
            : undefined
          : v.reason
            ? { reason: v.reason }
            : undefined,
      ),
    // A 409 means someone decided first: refresh either way.
    onSettled: refresh,
  });
}
