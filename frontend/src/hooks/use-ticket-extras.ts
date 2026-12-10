"use client";

/**
 * Ticket page extras: related tickets, approvals, tasks, time, side conversations,
 * Jira, orders and payments. Types are deliberately loose (no OpenAPI spec yet) and
 * every card must degrade quietly: see `quietReason`.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { ApiError, api, createIdempotency, listOf } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type { TicketShare } from "@/lib/api/types";
import { fmtMinutes } from "@/lib/format";

export type ExtraKind =
  "related" | "approvals" | "tasks" | "time" | "side" | "jira" | "orders" | "payments";

export const extraKeys = {
  all: (ticketId: string) => ["ticket-extras", ticketId] as const,
  one: (ticketId: string, kind: ExtraKind) => ["ticket-extras", ticketId, kind] as const,
};

/* ---------- types (loose on purpose) ---------- */

export interface TicketRef {
  id: string;
  label?: string;
  subject?: string;
  status?: string;
  team_id?: string | null;
  team_name?: string | null;
}

export interface RelatedCard {
  parent: TicketRef | null;
  children: TicketRef[];
  links: TicketRef[];
  merges: TicketRef[];
}

export interface Approval {
  id: string;
  title?: string;
  note?: string;
  status?: string;
  approver_id?: string;
  approver_name?: string;
  decided_by_name?: string | null;
  decision_note?: string | null;
  /** Asked by an outside AI agent: no requester or approver person. */
  asked_by_ai?: boolean;
  key_name?: string | null;
  created_at?: string;
}

export interface TicketTask {
  id: string;
  title: string;
  done?: boolean;
  due_at?: string | null;
  owner_id?: string | null;
  owner_name?: string | null;
}

export interface TimeEntry {
  id: string;
  ticket_id: string;
  minutes: number;
  note?: string | null;
  billable?: boolean;
  member_id?: string | null;
  member_name?: string | null;
  logged_at?: string;
  ticket_label?: string | null;
}
export interface Timer {
  ticket_id: string;
  ticket_label: string;
  ticket_subject: string;
  started_at: string;
  elapsed_seconds: number;
  stale: boolean;
}
export interface TimeLog {
  entries: TimeEntry[];
  total_minutes: number;
  billable_minutes: number;
  running: Timer | null;
}

export interface SideMessage {
  id?: string;
  body?: string;
  from?: string | null;
  author_name?: string | null;
  direction?: string | null;
  created_at?: string;
}
export interface SideConversation {
  id: string;
  via: "email" | "slack" | (string & {});
  subject?: string | null;
  to?: string[] | string | null;
  channel?: string | null;
  status?: string | null;
  messages: SideMessage[];
  created_at?: string;
}

export interface JiraIssue {
  key: string;
  summary?: string | null;
  status?: string | null;
  url?: string | null;
}

/** Orders and payments share the same envelope. */
export interface CommerceCard {
  available: boolean;
  message?: string | null;
  items: Record<string, unknown>[];
}

/* ---------- helpers ---------- */

/** Message for an optional card that cannot load; null = a real, retryable error. */
export function quietReason(e: unknown): string | null {
  if (e instanceof ApiError && [402, 403, 404, 503].includes(e.status)) {
    if (e.status === 403) return "You don't have access to this.";
    if (e.status === 402) return "Not included in your plan.";
    if (e.status === 503) return e.message || "Not available right now.";
    return "Not available for this ticket.";
  }
  return null;
}

function useExtra<S>(
  ticketId: string,
  kind: ExtraKind,
  path: string,
  select: (d: unknown) => S,
  enabled = true,
) {
  return useQuery<unknown, Error, S>({
    queryKey: extraKeys.one(ticketId, kind),
    queryFn: () => api.get<unknown>(`tickets/${encodeURIComponent(ticketId)}/${path}`),
    select,
    enabled,
    retry: (n, e) => !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 2,
    staleTime: 15_000,
  });
}

const obj = (d: unknown): Record<string, unknown> =>
  d && typeof d === "object" && !Array.isArray(d) ? (d as Record<string, unknown>) : {};

function ref(x: unknown): TicketRef | null {
  const o = obj(x);
  const id = o.id ?? o.ticket_id;
  return id ? ({ ...o, id: String(id) } as TicketRef) : null;
}
const refs = (x: unknown) =>
  (Array.isArray(x) ? x : []).map(ref).filter((r): r is TicketRef => !!r);

/** Mutation with a per-hook idempotency key that is reused only for an identical retry. */
function useExtraMutation<V, R = unknown>(
  ticketId: string,
  kinds: ExtraKind[],
  run: (v: V, headers: Record<string, string>) => Promise<R>,
  opts: { creating?: boolean; invalidateTicket?: boolean } = {},
) {
  const qc = useQueryClient();
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: (v: V) => run(v, opts.creating ? idem.header(JSON.stringify(v)) : {}),
    onSuccess: () => {
      idem.done();
      for (const k of kinds) {
        qc.invalidateQueries({ queryKey: extraKeys.one(ticketId, k) });
        if (k === "time") qc.invalidateQueries({ queryKey: queryKeys.tickets.time(ticketId) });
      }
      if (opts.invalidateTicket) qc.invalidateQueries({ queryKey: ["tickets"] });
    },
    onError: (e) => {
      if (!(e instanceof ApiError) || [404, 409, 413, 422].includes(e.status)) idem.done();
    },
  });
}

const t = (id: string) => `tickets/${encodeURIComponent(id)}`;

/* ---------- related ---------- */

export function useRelated(ticketId: string) {
  return useExtra<RelatedCard>(ticketId, "related", "related", (d) => {
    const o = obj(d);
    return {
      parent: ref(o.parent),
      children: refs(o.children),
      links: refs(o.links),
      merges: refs(o.merges),
    };
  });
}

export function useMergeTicket(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["related"],
    (v: { into_id: string }, h) => api.post(`${t(ticketId)}/merge`, v, h),
    { creating: true, invalidateTicket: true },
  );
}
export function useLinkTicket(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["related"],
    (v: { other_id: string }, h) => api.post(`${t(ticketId)}/links`, v, h),
    { creating: true },
  );
}
export function useUnlinkTicket(ticketId: string) {
  return useExtraMutation(ticketId, ["related"], (otherId: string) =>
    api.delete(`${t(ticketId)}/links/${encodeURIComponent(otherId)}`),
  );
}
export function useCreateChild(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["related"],
    (v: { subject: string; team_id: string; description?: string }, h) =>
      api.post(`${t(ticketId)}/children`, v, h),
    { creating: true, invalidateTicket: true },
  );
}

/* ---------- approvals ---------- */

export function useApprovals(ticketId: string) {
  return useExtra<Approval[]>(ticketId, "approvals", "approvals", (d) =>
    listOf<Approval>(d).filter((a) => a && a.id),
  );
}
export function useAskApproval(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["approvals"],
    (v: { approver_id: string; title: string; note?: string }, h) =>
      api.post(`${t(ticketId)}/approvals`, v, h),
    { creating: true },
  );
}

/* ---------- tasks ---------- */

/** `1h`, `4h`, `tomorrow` are sent as typed; a date is sent as an ISO date/time. */
export type TaskDue = "1h" | "4h" | "tomorrow" | (string & {});

export function useTasks(ticketId: string) {
  return useExtra<TicketTask[]>(ticketId, "tasks", "tasks", (d) =>
    listOf<TicketTask>(d).filter((x) => x && x.id),
  );
}
export function useAddTask(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["tasks"],
    (v: { title: string; due?: TaskDue; owner_id?: string }, h) =>
      api.post(`${t(ticketId)}/tasks`, v, h),
    { creating: true },
  );
}
export function useUpdateTask(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["tasks"],
    (v: {
      id: string;
      title?: string;
      done?: boolean;
      due?: TaskDue | null;
      owner_id?: string | null;
    }) => {
      const { id, ...body } = v;
      return api.patch(`tasks/${encodeURIComponent(id)}`, body);
    },
  );
}

/* ---------- time ---------- */

export function useTimeLog(ticketId: string, enabled = true) {
  return useQuery<unknown, Error, TimeLog>({
    queryKey: queryKeys.tickets.time(ticketId),
    queryFn: () => api.get<unknown>(`${t(ticketId)}/time`),
    enabled,
    retry: (n, e) => !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 2,
    staleTime: 15_000,
    select: (d) => {
      const o = obj(d);
      const entries = listOf<TimeEntry>(o.entries ?? o.items ?? d).filter((e) => e && e.id);
      const sum = (f: (e: TimeEntry) => boolean) =>
        entries.reduce((n, e) => (f(e) ? n + (Number(e.minutes) || 0) : n), 0);
      return {
        entries,
        total_minutes: Number(o.total_minutes ?? o.total) || sum(() => true),
        billable_minutes:
          Number(o.billable_minutes ?? o.billable_total) || sum((e) => !!e.billable),
        running: o.running ? (o.running as unknown as Timer) : null,
      };
    },
  });
}
export function useLogTime(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["time"],
    (v: { minutes: number; note?: string; billable: boolean }, h) =>
      api.post(`${t(ticketId)}/time`, v, h),
    { creating: true },
  );
}
export function useDeleteTime(ticketId: string) {
  return useExtraMutation(ticketId, ["time"], (entryId: string) =>
    api.delete(`time/${encodeURIComponent(entryId)}`),
  );
}

function useTimerMutation<V, R>(
  ticketId: string,
  run: (v: V, headers: Record<string, string>) => Promise<R>,
  creating = false,
  updateCache?: (data: R) => void,
) {
  const qc = useQueryClient();
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: (v: V) => run(v, creating ? idem.header(JSON.stringify(v)) : {}),
    onSuccess: (data) => {
      idem.done();
      updateCache?.(data);
      qc.invalidateQueries({ queryKey: queryKeys.tickets.time(ticketId) });
      qc.invalidateQueries({ queryKey: queryKeys.timer.mine });
    },
    onError: (e) => {
      if (!(e instanceof ApiError) || [404, 409, 413, 422].includes(e.status)) idem.done();
      if (e instanceof ApiError && e.status === 409 && e.code !== "TimerStale") {
        qc.refetchQueries({ queryKey: queryKeys.tickets.time(ticketId) });
        qc.refetchQueries({ queryKey: queryKeys.timer.mine });
      }
    },
  });
}

export function useMyTimer(enabled = true) {
  return useQuery({
    queryKey: queryKeys.timer.mine,
    queryFn: () => api.get<Timer | null>("me/timer"),
    enabled,
    retry: false,
    staleTime: 60_000,
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
  });
}

interface StartTimerResponse {
  running: Timer;
  stopped: (TimeEntry & { ticket_label: string }) | null;
}

export function useStartTimer(ticketId: string) {
  const qc = useQueryClient();
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: () =>
      api.post<StartTimerResponse>(`${t(ticketId)}/time/timer`, undefined, idem.header("start")),
    onSuccess: ({ running, stopped }) => {
      idem.done();
      qc.setQueryData(queryKeys.timer.mine, running);
      qc.setQueryData(queryKeys.tickets.time(ticketId), (current: unknown) =>
        current ? { ...obj(current), running } : current,
      );
      qc.invalidateQueries({ queryKey: queryKeys.tickets.time(ticketId) });
      if (stopped?.ticket_id) {
        // The replaced ticket's cached log must not keep showing the timer as running.
        qc.setQueryData(queryKeys.tickets.time(stopped.ticket_id), (current: unknown) =>
          current ? { ...obj(current), running: null } : current,
        );
        qc.invalidateQueries({ queryKey: queryKeys.tickets.time(stopped.ticket_id) });
      }
      qc.invalidateQueries({ queryKey: queryKeys.timer.mine });
      if (stopped) {
        toast.success(
          `Logged ${fmtMinutes(stopped.minutes)}${stopped.ticket_label ? ` on ${stopped.ticket_label}` : ""}`,
        );
      }
    },
    onError: (e) => {
      if (!(e instanceof ApiError) || [404, 409, 413, 422].includes(e.status)) idem.done();
      if (e instanceof ApiError && e.status === 409 && e.code !== "TimerStale") {
        qc.refetchQueries({ queryKey: queryKeys.tickets.time(ticketId) });
        qc.refetchQueries({ queryKey: queryKeys.timer.mine });
      }
    },
  });
}

export interface StopTimerInput {
  minutes?: number;
  note?: string;
  billable?: boolean;
}

export function useStopTimer(ticketId: string) {
  const qc = useQueryClient();
  return useTimerMutation<StopTimerInput, TimeEntry>(
    ticketId,
    (body, headers) => api.post(`${t(ticketId)}/time/timer/stop`, body, headers),
    true,
    () => {
      qc.setQueryData(queryKeys.timer.mine, null);
      qc.setQueryData(queryKeys.tickets.time(ticketId), (current: unknown) =>
        current ? { ...obj(current), running: null } : current,
      );
    },
  );
}

export function useChangeTime(ticketId: string) {
  return useTimerMutation<
    { id: string; minutes?: number; note?: string; billable?: boolean },
    TimeEntry
  >(ticketId, ({ id, ...body }) =>
    api.patch<TimeEntry>(`time/${encodeURIComponent(id)}`, body).then((r) => r.data),
  );
}

/* ---------- side conversations ---------- */

export function useSideConversations(ticketId: string, enabled = true) {
  return useExtra<SideConversation[]>(
    ticketId,
    "side",
    "side-conversations",
    (d) =>
      listOf<SideConversation>(d)
        .filter((s) => s && s.id)
        .map((s) => ({ ...s, messages: Array.isArray(s.messages) ? s.messages : [] })),
    enabled,
  );
}
export function useStartSideEmail(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["side"],
    (v: { to: string[]; subject: string; body: string }, h) =>
      api.post(`${t(ticketId)}/side-conversations`, v, h),
    { creating: true },
  );
}
export function useStartSideSlack(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["side"],
    (v: { channel: string; body: string }, h) =>
      api.post(`${t(ticketId)}/side-conversations/slack`, v, h),
    { creating: true },
  );
}
export function useSideReply(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["side"],
    (v: { side_id: string; body: string }, h) =>
      api.post(`side-conversations/${encodeURIComponent(v.side_id)}/messages`, { body: v.body }, h),
    { creating: true },
  );
}

/* ---------- Jira ---------- */

export function useJira(ticketId: string, enabled = true) {
  return useExtra<JiraIssue[]>(
    ticketId,
    "jira",
    "jira",
    (d) => listOf<JiraIssue>(d).filter((j) => j && j.key),
    enabled,
  );
}
export function useCreateJira(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["jira"],
    (v: { project?: string; summary?: string; description?: string; issue_type?: string }, h) =>
      api.post(`${t(ticketId)}/jira`, v, h),
    { creating: true },
  );
}
export function useLinkJira(ticketId: string) {
  return useExtraMutation(
    ticketId,
    ["jira"],
    (v: { key: string }, h) => api.post(`${t(ticketId)}/jira/link`, v, h),
    { creating: true },
  );
}
export function useUnlinkJira(ticketId: string) {
  return useExtraMutation(ticketId, ["jira"], (key: string) =>
    api.delete(`${t(ticketId)}/jira/${encodeURIComponent(key)}`),
  );
}

/* ---------- orders and payments ---------- */

function commerce(d: unknown): CommerceCard {
  const o = obj(d);
  const items = listOf<Record<string, unknown>>(o.orders ?? o.payments ?? o.items ?? d).filter(
    (x) => x && typeof x === "object",
  );
  return {
    available: o.available !== false,
    message: typeof o.message === "string" ? o.message : null,
    items,
  };
}
export function useOrders(ticketId: string) {
  return useExtra<CommerceCard>(ticketId, "orders", "orders", commerce);
}
export function usePayments(ticketId: string) {
  return useExtra<CommerceCard>(ticketId, "payments", "payments", commerce);
}

/* ---------- shared with colleagues (customer portal) ---------- */

export function useTicketShares(ticketId: string) {
  return useQuery({
    queryKey: queryKeys.tickets.shares(ticketId),
    queryFn: async () => listOf<TicketShare>(await api.get<unknown>(`${t(ticketId)}/shares`)),
    retry: false,
    staleTime: 15_000,
  });
}

export function useRemoveTicketShare(ticketId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (shareId: string) =>
      api.delete<void>(`${t(ticketId)}/shares/${encodeURIComponent(shareId)}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.tickets.shares(ticketId) }),
  });
}
