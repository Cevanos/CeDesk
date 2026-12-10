"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, listOf } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type { Leave, LeaveInput, LeavePreview, LeaveScope } from "@/lib/api/types";

const base = (memberId: string) => `agents/${encodeURIComponent(memberId)}/leave`;

/** What a leave would hand over. Re-reads when the dates or the scope change. */
export function useLeavePreview(
  memberId: string,
  from: string,
  to: string,
  scope: LeaveScope | null,
  enabled = true,
) {
  return useQuery({
    enabled: enabled && !!from && !!to && to >= from,
    queryKey: queryKeys.leave.preview(memberId, from, to, scope),
    queryFn: () =>
      api.get<LeavePreview>(
        `agents/${encodeURIComponent(memberId)}/leave-preview?from_date=${from}&to_date=${to}${
          scope ? `&scope=${scope}` : ""
        }`,
      ),
    placeholderData: keepPreviousData,
    retry: false,
  });
}

/** Leaves that are planned or going on. */
export function useLeaves(memberId: string, enabled = true) {
  return useQuery({
    enabled,
    queryKey: queryKeys.leave.list(memberId),
    queryFn: () => api.get<unknown>(base(memberId)),
    select: (d) => listOf<Leave>(d),
    // A leave stays `activating` while the worker hands tickets over; the counts are live.
    refetchInterval: (q) =>
      q.state.data && listOf<Leave>(q.state.data).some((l) => l.status === "activating")
        ? 5_000
        : 60_000,
  });
}

function useRefreshLeave() {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: queryKeys.leave.all });
    qc.invalidateQueries({ queryKey: queryKeys.agents.all });
    qc.invalidateQueries({ queryKey: ["tickets"] });
  };
}

export function useCreateLeave(memberId: string) {
  const refresh = useRefreshLeave();
  return useMutation({
    meta: { loud422: true },
    mutationFn: (v: LeaveInput) => api.post<Leave>(base(memberId), v),
    onSuccess: refresh,
  });
}

/** Cancels a leave that has not started, or ends one that has, now. */
export function useEndLeave(memberId: string) {
  const refresh = useRefreshLeave();
  return useMutation({
    mutationFn: (leaveId: string) =>
      api.delete<Leave>(`${base(memberId)}/${encodeURIComponent(leaveId)}`),
    onSettled: refresh,
  });
}
