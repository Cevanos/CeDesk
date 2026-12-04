"use client";

import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { api, listOf } from "@/lib/api/client";
import type {
  Company,
  CompanyBackfillResult,
  CompanyDetail,
  CompanyMembersPage,
  CompanyTickets,
} from "@/lib/api/companies-types";
import type { ContactRow } from "@/lib/api/contacts-types";
import { queryKeys } from "@/lib/api/query-keys";
import type { TicketSummary } from "@/lib/api/types";

const PAGE = 50;

const cursorOf = (raw: unknown): string | null => {
  const c = (raw as { next_cursor?: unknown } | null)?.next_cursor;
  return typeof c === "string" ? c : null;
};

/** The companies list, searchable by name. */
export function useCompanyList(q: string) {
  return useInfiniteQuery({
    queryKey: queryKeys.companies.list(q),
    queryFn: async ({ pageParam, signal }) => {
      const raw = await api.get<unknown>(
        "companies",
        { q: q.trim() || undefined, limit: PAGE, cursor: pageParam },
        signal,
      );
      return { items: listOf<Company>(raw), next_cursor: cursorOf(raw) };
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
    staleTime: 15_000,
  });
}

/** A short search for the company pickers. */
export function useCompanySearch(q: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.companies.list(`picker:${q}`),
    queryFn: async ({ signal }) =>
      listOf<Company>(
        await api.get<unknown>("companies", { q: q.trim() || undefined, limit: 8 }, signal),
      ),
    enabled,
    placeholderData: keepPreviousData,
    staleTime: 15_000,
  });
}

export function useCompany(id: string | undefined) {
  return useQuery({
    queryKey: queryKeys.companies.detail(id ?? ""),
    queryFn: ({ signal }) => api.get<CompanyDetail>(`companies/${id}`, undefined, signal),
    enabled: !!id,
    staleTime: 15_000,
  });
}

export function useCompanyMembers(id: string, enabled = true) {
  return useInfiniteQuery({
    queryKey: queryKeys.companies.members(id),
    queryFn: async ({ pageParam, signal }): Promise<CompanyMembersPage> => {
      const raw = await api.get<unknown>(
        `companies/${id}/members`,
        { limit: PAGE, cursor: pageParam },
        signal,
      );
      const o = (raw ?? {}) as { members?: ContactRow[] };
      return {
        members: Array.isArray(o.members) ? o.members : listOf<ContactRow>(raw),
        next_cursor: cursorOf(raw),
      };
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled,
  });
}

export function useCompanyTickets(id: string, enabled = true) {
  return useInfiniteQuery({
    queryKey: queryKeys.companies.tickets(id),
    queryFn: async ({ pageParam, signal }): Promise<CompanyTickets> => {
      const raw = await api.get<Record<string, unknown>>(
        `companies/${id}/tickets`,
        { limit: PAGE, cursor: pageParam },
        signal,
      );
      return {
        company: raw.company as Company,
        tickets: Array.isArray(raw.tickets) ? (raw.tickets as TicketSummary[]) : [],
        next_cursor: cursorOf(raw),
      };
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled,
  });
}

/** Linking changes a contact's company and organisation text, and the numbers on tickets. */
function useRefreshAfterLink() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: queryKeys.companies.all });
    void qc.invalidateQueries({ queryKey: queryKeys.contacts.all });
    void qc.invalidateQueries({ queryKey: queryKeys.tickets.all });
  };
}

/** A 409 here (duplicate name, limit reached) is shown by the dialog, not the global toast. */
export function useCreateCompany() {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (name: string) => api.post<Company>("companies", { name }),
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.companies.all }),
  });
}

export function useRenameCompany(id: string) {
  const refresh = useRefreshAfterLink();
  return useMutation({
    meta: { silent: true },
    mutationFn: (name: string) =>
      api.patch<Company>(`companies/${id}`, { name }).then((r) => r.data),
    // The name is also the members' organisation text.
    onSuccess: refresh,
  });
}

export function useDeleteCompany(id: string) {
  const refresh = useRefreshAfterLink();
  return useMutation({
    mutationFn: () => api.delete<void>(`companies/${id}`),
    onSuccess: refresh,
  });
}

export function useAddCompanyMembers(id: string) {
  const refresh = useRefreshAfterLink();
  return useMutation({
    meta: { silent: true },
    mutationFn: (contactIds: string[]) =>
      api.post<{ linked: number }>(`companies/${id}/members`, { contact_ids: contactIds }),
    onSuccess: refresh,
  });
}

export function useRemoveCompanyMember(id: string) {
  const refresh = useRefreshAfterLink();
  return useMutation({
    mutationFn: (contactId: string) => api.delete<void>(`companies/${id}/members/${contactId}`),
    onSuccess: refresh,
  });
}

/** Works in batches: call again while `remaining` is above zero. */
export function useCompanyBackfill() {
  const refresh = useRefreshAfterLink();
  return useMutation({
    meta: { silent: true },
    mutationFn: () => api.post<CompanyBackfillResult>("companies/from-organizations"),
    onSuccess: refresh,
  });
}

/** Link a contact to a company (`companyId`), or unlink it (`null`). */
export function useSetContactCompany(contactId: string) {
  const refresh = useRefreshAfterLink();
  return useMutation({
    meta: { silent: true },
    mutationFn: (companyId: string | null) =>
      api.patch(`contacts/${contactId}/profile`, { company_id: companyId }),
    onSuccess: refresh,
  });
}
