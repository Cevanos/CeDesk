"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, request } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type { Holiday, SlaPolicy, SlaSettings, SlaTarget } from "@/lib/api/types";

/** Everyone can read the SLA settings; only Admin can change them. */
export function useSla() {
  return useQuery({
    queryKey: queryKeys.sla.all,
    queryFn: () => api.get<SlaSettings>("sla"),
    staleTime: 60_000,
  });
}

export function useSaveSlaTargets() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (
      targets: Pick<SlaTarget, "priority" | "first_reply_minutes" | "resolve_minutes">[],
    ) => api.put<SlaSettings>("sla/targets", { targets }),
    onSuccess: (data) => qc.setQueryData(queryKeys.sla.all, data),
  });
}

export type SlaPolicyInput = Pick<
  SlaPolicy,
  | "name"
  | "enabled"
  | "vip_only"
  | "channels"
  | "priorities"
  | "first_reply_minutes"
  | "resolve_minutes"
> & { calendar_id?: string | null };

/** The write endpoints answer with different shapes, so refetch instead of trusting them. */
function useRefreshSla() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: queryKeys.sla.all });
}

/** Add `preview: true` to ask "what would this do?" without saving (answer has `affected_open_tickets`). */
export interface PreviewFlag {
  preview?: boolean;
}

function send<T>(
  method: "POST" | "PUT" | "PATCH",
  path: string,
  body: unknown,
  preview?: boolean,
): Promise<T> {
  return request<T>(path, { method, body, query: preview ? { preview: true } : undefined }).then(
    (r) => r.data,
  );
}

/** Replace the whole ordered list of policies. The last one is the catch-all. */
export function useSaveSlaPolicies() {
  const refresh = useRefreshSla();
  return useMutation({
    mutationFn: ({ policies, preview }: { policies: SlaPolicyInput[] } & PreviewFlag) =>
      send<SlaSettings>("PUT", "sla/policies", { policies }, preview),
    onSuccess: (_d, v) => {
      if (v.preview) return undefined;
      return refresh();
    },
  });
}

/** Go back to the built-in policies. */
export function useResetSlaPolicies() {
  const refresh = useRefreshSla();
  return useMutation({
    mutationFn: () => api.put<unknown>("sla/policies", { reset: true }),
    onSuccess: refresh,
  });
}

export interface SlaCalendarInput {
  timezone: string;
  /** ISO weekdays: 1 = Monday ... 7 = Sunday */
  days: number[];
  /** "HH:MM" */
  opens: string;
  closes: string;
  always_open: boolean;
}

/** The Default calendar's hours. */
export function useSaveSlaCalendar() {
  const refresh = useRefreshSla();
  return useMutation({
    mutationFn: ({ preview, ...body }: SlaCalendarInput & PreviewFlag) =>
      send<SlaSettings>("PUT", "sla/calendar", body, preview),
    onSuccess: (_d, v) => {
      if (v.preview) return undefined;
      return refresh();
    },
  });
}

/** Add (no id) or change (id) an extra calendar. Admin only. */
export function useSaveExtraCalendar() {
  const refresh = useRefreshSla();
  return useMutation({
    mutationFn: ({
      id,
      preview,
      ...body
    }: SlaCalendarInput & PreviewFlag & { id?: string; name: string }) =>
      id
        ? send<SlaSettings>("PUT", `sla/calendars/${encodeURIComponent(id)}`, body, preview)
        : send<SlaSettings>("POST", "sla/calendars", body),
    onSuccess: (_d, v) => {
      if (v.preview) return undefined;
      return refresh();
    },
  });
}

export function useDeleteExtraCalendar() {
  const refresh = useRefreshSla();
  return useMutation({
    mutationFn: (id: string) => api.delete<SlaSettings>(`sla/calendars/${encodeURIComponent(id)}`),
    onSuccess: refresh,
  });
}

/** Add (no id) or edit (id) a holiday. No `calendar_id`: the Default calendar. */
export function useSaveHoliday() {
  const refresh = useRefreshSla();
  return useMutation({
    mutationFn: ({
      id,
      preview,
      ...body
    }: Pick<Holiday, "day" | "name"> & PreviewFlag & { id?: string; calendar_id?: string }) =>
      id
        ? send<SlaSettings>("PATCH", `holidays/${encodeURIComponent(id)}`, body, preview)
        : send<SlaSettings>("POST", "holidays", body, preview),
    onSuccess: (_d, v) => {
      if (v.preview) return undefined;
      return refresh();
    },
  });
}

export function useDeleteHoliday() {
  const refresh = useRefreshSla();
  return useMutation({
    mutationFn: (id: string) => api.delete<void>(`holidays/${id}`),
    onSuccess: refresh,
  });
}
