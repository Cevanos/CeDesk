"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, api, createIdempotency, listOf } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type { ScheduledReply } from "@/lib/api/types";

const base = (id: string) => `tickets/${encodeURIComponent(id)}/messages/scheduled`;

/** Scheduled and returned replies on a ticket, soonest first. */
export function useScheduledReplies(ticketId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.tickets.scheduled(ticketId),
    queryFn: () => api.get<unknown>(base(ticketId)),
    select: (d) => listOf<ScheduledReply>(d),
    // Held replies and replies sent by the worker change without any click here.
    refetchInterval: 60_000,
  });
}

export interface ScheduleInput {
  body: string;
  send_at: string;
  hold_if_replied?: boolean;
  attachment_ids?: string[];
}

/** Refetch the list, and the thread when a reply may just have gone out. */
function useSettle(ticketId: string) {
  const qc = useQueryClient();
  return (thread = false) => {
    qc.invalidateQueries({ queryKey: queryKeys.tickets.scheduled(ticketId) });
    if (thread) qc.invalidateQueries({ queryKey: queryKeys.tickets.detail(ticketId) });
  };
}

export function useScheduleReply(ticketId: string) {
  const settle = useSettle(ticketId);
  const [idem] = useState(createIdempotency);
  return useMutation({
    meta: { loud422: true },
    mutationFn: (v: ScheduleInput) =>
      api.post<ScheduledReply>(base(ticketId), v, idem.header(JSON.stringify(v))),
    onSuccess: () => {
      idem.done();
      settle();
    },
    onError: (e) => {
      if (!(e instanceof ApiError) || [409, 422].includes(e.status)) idem.done();
    },
  });
}

export function useEditScheduledReply(ticketId: string) {
  const settle = useSettle(ticketId);
  return useMutation({
    meta: { loud422: true },
    mutationFn: ({
      id,
      ...body
    }: {
      id: string;
      body?: string;
      send_at?: string;
      hold_if_replied?: boolean;
    }) => api.patch<ScheduledReply>(`${base(ticketId)}/${encodeURIComponent(id)}`, body),
    onSettled: () => settle(),
  });
}

export function useCancelScheduledReply(ticketId: string) {
  const settle = useSettle(ticketId);
  return useMutation({
    mutationFn: (id: string) => api.delete(`${base(ticketId)}/${encodeURIComponent(id)}`),
    onSettled: () => settle(),
  });
}

export function useSendScheduledNow(ticketId: string) {
  const settle = useSettle(ticketId);
  return useMutation({
    mutationFn: (id: string) =>
      api.post<ScheduledReply>(`${base(ticketId)}/${encodeURIComponent(id)}/send-now`),
    onSettled: () => settle(true),
  });
}
