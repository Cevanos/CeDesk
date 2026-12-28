"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, listOf } from "@/lib/api/client";

export type ApiKeyAccess = "read" | "read_write" | "admin" | "ai_agent";

export interface ApiKeyRow {
  id: string;
  name?: string;
  prefix?: string;
  last4?: string;
  access?: ApiKeyAccess;
  hint?: string;
  /** AI agent keys only: the teams it may read. Empty means every team. */
  team_ids?: string[];
  /** The member the key acts as. Only they can rotate it. */
  created_by?: string;
  created_by_name?: string | null;
  /** null: works until it is revoked. Past dates mean expired (revoked_at stays null). */
  expires_at?: string | null;
  revoked_at?: string | null;
  revoked_by_name?: string | null;
  created_at?: string;
  last_used_at?: string | null;
}

/** Creation answer: the full key is only here, once. */
export interface ApiKeyCreated extends ApiKeyRow {
  key?: string;
  token?: string;
  secret?: string;
}

export const apiKeysKey = ["api-keys"] as const;

export function useApiKeys() {
  return useQuery({
    queryKey: apiKeysKey,
    queryFn: () => api.get<unknown>("api-keys"),
    select: listOf<ApiKeyRow>,
  });
}

export function useCreateApiKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      name: string;
      access: ApiKeyAccess;
      team_ids?: string[];
      /** 1 to 3650. Leave out for a key with no end date. */
      expires_in_days?: number;
    }) => api.post<ApiKeyCreated>("api-keys", body),
    onSuccess: () => qc.invalidateQueries({ queryKey: apiKeysKey }),
  });
}

export function useRevokeApiKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.delete<void>(`api-keys/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: apiKeysKey }),
  });
}

/**
 * Gives the key a new secret; the old one stops working at once. Without `expires_in_days`
 * the end date stays as it was (required when the key has already expired).
 */
export function useRotateApiKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, expires_in_days }: { id: string; expires_in_days?: number }) =>
      api.post<ApiKeyCreated>(
        `api-keys/${id}/rotate`,
        expires_in_days === undefined ? {} : { expires_in_days },
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: apiKeysKey }),
  });
}
