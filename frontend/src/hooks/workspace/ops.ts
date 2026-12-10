"use client";

import { useQuery } from "@tanstack/react-query";

import { ApiError, api } from "@/lib/api/client";
import type { OpsStatus } from "@/lib/api/differentiator-types";
import { queryKeys } from "@/lib/api/query-keys";

/**
 * GET /ops/status. A 404 means the page is switched off for this person or server, so callers
 * hide the entry. No automatic refresh: the page has a "Check again" button.
 */
export function useOpsStatus(enabled = true) {
  return useQuery({
    queryKey: queryKeys.ops.status,
    enabled,
    queryFn: () => api.get<OpsStatus>("ops/status"),
    retry: (n, e) => !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 1,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });
}
