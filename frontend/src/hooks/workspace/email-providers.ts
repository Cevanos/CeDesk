"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError, listOf } from "@/lib/api/client";
import type {
  CatalogEntry,
  ProviderBody,
  ProviderOut,
  ProviderTestResult,
  RetryAllResult,
} from "@/lib/api/email-provider-types";
import { queryKeys } from "@/lib/api/query-keys";
import type { EmailAddress } from "@/lib/api/types";

/**
 * The kinds the server offers. When the server has providers off every route answers 404,
 * so a 404 here means "hide the Providers tab" (`available === false`).
 */
export function useProviderCatalog(enabled = true) {
  const q = useQuery({
    queryKey: queryKeys.emailProviders.catalog,
    queryFn: () => api.get<unknown>("email-providers/catalog"),
    select: listOf<CatalogEntry>,
    enabled,
    staleTime: 10 * 60_000,
    retry: false,
  });
  const off = q.error instanceof ApiError && (q.error.status === 404 || q.error.status === 403);
  return { ...q, available: q.isSuccess ? true : off ? false : undefined };
}

export function useProviders(enabled = true) {
  return useQuery({
    queryKey: queryKeys.emailProviders.list,
    queryFn: () => api.get<unknown>("email-providers"),
    select: listOf<ProviderOut>,
    enabled,
    staleTime: 30_000,
  });
}

function useRefresh() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: queryKeys.emailProviders.all });
    void qc.invalidateQueries({ queryKey: queryKeys.emailAddresses.all });
  };
}

export function useSaveProvider() {
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ id, ...body }: ProviderBody & { id?: string }) =>
      id
        ? api.patch<ProviderOut>(`email-providers/${id}`, body).then((r) => r.data)
        : api.post<ProviderOut>("email-providers", body),
    onSuccess: refresh,
  });
}

export function useDeleteProvider() {
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ id, moveToServer }: { id: string; moveToServer?: boolean }) =>
      api.delete<void>(`email-providers/${id}${moveToServer ? "?move_to_server=true" : ""}`),
    onSuccess: refresh,
  });
}

export function useTestProvider() {
  const refresh = useRefresh();
  return useMutation({
    mutationFn: (id: string) => api.post<ProviderTestResult>(`email-providers/${id}/test`),
    onSuccess: refresh,
  });
}

/** Which provider a support address sends through (`null` = the workspace default). */
export function useSetAddressProvider() {
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ id, provider_id }: { id: string; provider_id: string | null }) =>
      api.put<EmailAddress>(`email-addresses/${id}/provider`, { provider_id }),
    onSuccess: refresh,
  });
}

export function useRetryFailedEmails() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { provider_id: string; reroute: boolean }) =>
      api.post<RetryAllResult>("email/failed/retry", body),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.failed.emails }),
  });
}
