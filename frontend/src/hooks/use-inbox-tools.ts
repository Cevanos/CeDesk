"use client";

import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { createElement, useState } from "react";
import { toast } from "sonner";

import type { TicketWithEtag } from "@/hooks/use-tickets";
import { ApiError, api, createIdempotency, downloadFilePost, request } from "@/lib/api/client";
import { apiMessage } from "@/lib/api/messages";
import { queryKeys } from "@/lib/api/query-keys";
import type {
  BulkAction,
  BulkResult,
  BulkUndoResult,
  FollowerList,
  SlaExplanation,
  Ticket,
  TranscriptResult,
} from "@/lib/api/types";

/** A ticket answer replaces the cached detail (with its new ETag); lists reload. */
function storeTicket(qc: QueryClient, id: string, r: { data: Ticket; etag: string | null }) {
  qc.setQueryData<TicketWithEtag>(queryKeys.tickets.detail(id), { ticket: r.data, etag: r.etag });
  qc.invalidateQueries({ queryKey: queryKeys.tickets.lists });
  qc.invalidateQueries({ queryKey: queryKeys.tickets.followers(id) });
}

function failed(qc: QueryClient, id: string, e: unknown) {
  toast.error(apiMessage(e));
  // A 409 on If-Match means the copy on screen is stale.
  if (e instanceof ApiError && e.status === 409) {
    qc.invalidateQueries({ queryKey: queryKeys.tickets.detail(id) });
  }
}

/** Snooze, or move the time of a snooze. `until` is an ISO time with a zone. */
export function useSnoozeTicket(id: string) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: ({ until, etag }: { until: string; etag: string | null }) =>
      request<Ticket>(`tickets/${id}/snooze`, {
        method: "POST",
        body: { until },
        headers: etag ? { "If-Match": etag } : undefined,
      }),
    onSuccess: (r) => storeTicket(qc, id, r),
    onError: (e) => failed(qc, id, e),
  });
}

export function useUnsnoozeTicket(id: string) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: () => request<Ticket>(`tickets/${id}/snooze`, { method: "DELETE" }),
    onSuccess: (r) => storeTicket(qc, id, r),
    onError: (e) => failed(qc, id, e),
  });
}

export function useFollowers(id: string) {
  return useQuery({
    queryKey: queryKeys.tickets.followers(id),
    queryFn: () => api.get<FollowerList>(`tickets/${id}/followers`),
    staleTime: 15_000,
  });
}

/** Follow / add a follower (your own id to follow). The answer is the new list. */
export function useAddFollower(id: string) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (memberId: string) =>
      api.post<FollowerList>(`tickets/${id}/followers`, { member_id: memberId }),
    onSuccess: (list) => qc.setQueryData(queryKeys.tickets.followers(id), list),
    onError: (e) => toast.error(apiMessage(e)),
  });
}

/** Unfollow / remove a follower. The answer is the new list. */
export function useRemoveFollower(id: string) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (memberId: string) =>
      api.delete<FollowerList>(`tickets/${id}/followers/${encodeURIComponent(memberId)}`),
    onSuccess: (list) => qc.setQueryData(queryKeys.tickets.followers(id), list),
    onError: (e) => toast.error(apiMessage(e)),
  });
}

export const BULK_MAX = 100;

/** One change on up to 100 tickets. 200 even when some fail: read `results`. */
export function useBulkTickets() {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (v: { ticket_ids: string[] } & BulkAction) =>
      api.post<BulkResult>("tickets/bulk", v),
    onError: (e) => toast.error(apiMessage(e)),
    onSettled: () => qc.invalidateQueries({ queryKey: queryKeys.tickets.all }),
  });
}

/** "3 restored, 1 skipped (changed since), 1 failed". */
export function undoSummary(r: Pick<BulkUndoResult, "restored" | "skipped" | "failed">): string {
  return `${r.restored} restored${r.skipped ? `, ${r.skipped} skipped (changed since)` : ""}${
    r.failed ? `, ${r.failed} failed` : ""
  }`;
}

const UNDO_NOTE = "Emails, notifications and rules that already ran aren't undone.";
const UNDO_REASONS_SHOWN = 5;

/** The result is shown here, not by the caller: the bulk bar is usually gone by the time
 * Undo is clicked (a fully successful bulk edit clears the selection). */
export function useUndoBulk() {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: ({ batchId }: { batchId: string; labels?: Record<string, string> }) =>
      api.post<BulkUndoResult>(`tickets/bulk/${encodeURIComponent(batchId)}/undo`),
    onSuccess: (r, { labels = {} }) => {
      qc.invalidateQueries({ queryKey: queryKeys.tickets.all });
      const bad = r.results.filter((x) => x.outcome !== "restored");
      const lines = bad
        .slice(0, UNDO_REASONS_SHOWN)
        .map((x) => `${labels[x.ticket_id] ?? "A ticket"}: ${x.reason ?? "Not restored."}`);
      if (bad.length > UNDO_REASONS_SHOWN)
        lines.push(`and ${bad.length - UNDO_REASONS_SHOWN} more`);
      const show = r.restored > 0 ? toast.success : toast.warning;
      show(undoSummary(r), {
        description: createElement(
          "div",
          null,
          ...[...lines, UNDO_NOTE].map((line, i) => createElement("p", { key: i }, line)),
        ),
        duration: bad.length ? 15_000 : 6_000,
      });
    },
    onError: (e) => toast.error(apiMessage(e)),
  });
}

export function useSlaExplanation(ticketId: string, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.tickets.slaExplanation(ticketId),
    queryFn: () => api.get<SlaExplanation>(`tickets/${ticketId}/sla-explanation`),
    enabled,
    retry: false,
  });
}

/** Email the customer-visible conversation. 202: queued, sent within a minute. */
export function useSendTranscript(id: string) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (to?: string) =>
      api.post<TranscriptResult>(`tickets/${id}/transcript`, to ? { to } : {}),
    // The history gets a "Transcript emailed" line.
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.tickets.detail(id) }),
  });
}

export type CaseFileMode = "shareable" | "internal";

/** Download the case file ZIP (a POST file download, like the report exports). */
export function useExportCaseFile(id: string) {
  return useMutation({
    meta: { silent: true },
    mutationFn: (body: { mode: CaseFileMode; include_files: boolean }) =>
      downloadFilePost(`tickets/${encodeURIComponent(id)}/case-file`, body, `${id}-case-file.zip`),
  });
}

export interface SplitResult {
  ticket_id: string;
  label: string;
  moved: number;
}

/** Move picked messages into a new ticket. The Idempotency-Key is reused only for an identical retry. */
export function useSplitTicket(id: string) {
  const qc = useQueryClient();
  const [idem] = useState(createIdempotency);
  return useMutation({
    meta: { silent: true },
    mutationFn: (body: { message_ids: string[]; subject?: string; assignee_id?: string | null }) =>
      api.post<SplitResult>(
        `tickets/${encodeURIComponent(id)}/split`,
        body,
        idem.header(JSON.stringify(body)),
      ),
    onSuccess: () => {
      idem.done();
      void qc.invalidateQueries({ queryKey: ["tickets"] });
    },
    onError: (e) => {
      if (!(e instanceof ApiError) || [403, 404, 409, 413, 422].includes(e.status)) idem.done();
    },
  });
}
