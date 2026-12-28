"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState, useSyncExternalStore } from "react";

import { ApiError, api, createIdempotency, listOf } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type {
  Article,
  ArticleAlternate,
  ArticleCategory,
  PortalFileLimits,
  PortalSession,
  PortalTicket,
  PortalTicketSummary,
  PublicCsat,
  PublicForm,
  PublicHelp,
  PublicType,
  ShareRole,
  TicketShare,
} from "@/lib/api/types";
import {
  browserLocale,
  isValidLocale,
  normalizeLocale,
  readLocaleCookie,
  saveLocaleCookie,
} from "@/lib/locale";
import { newId } from "@/lib/new-id";

/**
 * Customer-facing data hooks. Portal calls carry the customer's own cookie (set by the
 * proxy at sign-in); nothing here ever touches the agent session. A 401 is handled
 * by the page (it shows the code sign-in), never by the agent login redirect.
 */

/** The workspace slug from the address. The proxy only lets plain path segments through. */
export function useWorkspaceSlug(): string {
  const p = useParams<{ workspace?: string }>();
  return p.workspace ?? "";
}

export const seg = encodeURIComponent;

/** A ticket type from the server, with `fields` always a list (older servers sent none). */
const withFields = (t: PublicType): PublicType => ({
  ...t,
  fields: Array.isArray(t.fields) ? t.fields : [],
});

export const isUnauthorized = (e: unknown) => e instanceof ApiError && e.status === 401;

/** 4xx means the server understood and refused: the same Idempotency-Key must not be reused. */
const clientError = (e: unknown) => e instanceof ApiError && e.status >= 400 && e.status < 500;

/* ---------- CSAT by emailed link ---------- */

export function usePublicCsat(token: string | null) {
  return useQuery({
    queryKey: queryKeys.public.csat(token ?? ""),
    queryFn: () => api.get<PublicCsat>(`public/csat/${seg(token!)}`),
    enabled: !!token,
    retry: false,
    staleTime: Infinity,
  });
}

export function useSubmitPublicCsat(token: string) {
  return useMutation({
    mutationFn: (v: { score: number; comment?: string }) =>
      api.post<unknown>(`public/csat/${seg(token)}`, v),
    meta: { silent: true },
  });
}

/* ---------- Portal sign-in (email -> 6-digit code) ---------- */

export function useRequestCode(ws: string) {
  return useMutation({
    mutationFn: (email: string) => api.post<unknown>(`portal/${seg(ws)}/code`, { email }),
    meta: { silent: true },
  });
}

export function useCodeSignIn(ws: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { email: string; code: string }) =>
      api.post<PortalSession>(`portal/${seg(ws)}/session`, v),
    meta: { silent: true },
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.portal.all }),
  });
}

export function usePortalSignOut() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<void>("portal/sign-out"),
    meta: { silent: true },
    onSettled: () => qc.removeQueries({ queryKey: queryKeys.portal.all }),
  });
}

/* ---------- Portal tickets ---------- */

export function usePortalTickets(ws: string) {
  return useQuery({
    queryKey: queryKeys.portal.tickets(ws),
    queryFn: async () => listOf<PortalTicketSummary>(await api.get<unknown>("portal/tickets")),
    retry: false,
    staleTime: 15_000,
    // Signed out (401): re-checking on tab focus resets the query to pending and unmounts the
    // sign-in box mid-entry (e.g. when the customer switches to their mail app and back).
    refetchOnWindowFocus: (q) => !isUnauthorized(q.state.error),
  });
}

export function usePortalTicketTypes(ws: string) {
  return useQuery({
    queryKey: queryKeys.portal.types(ws),
    queryFn: async () =>
      listOf<PublicType>(await api.get<unknown>("portal/ticket-types")).map(withFields),
    retry: false,
    staleTime: 60_000,
  });
}

/** What the customer may attach (`GET portal/me`). Null while unknown, or when files are off. */
export function usePortalFileLimits(): PortalFileLimits | null {
  const me = useQuery({
    queryKey: queryKeys.portal.me,
    queryFn: () => api.get<PortalSession>("portal/me"),
    retry: false,
    staleTime: 60_000,
  });
  const files = me.data?.files;
  return files && files.enabled ? files : null;
}

/** Refresh the limits, e.g. after a 403 because an admin turned files off. */
export function useRefreshPortalMe() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: queryKeys.portal.me });
}

/** Multipart body for the `.../with-files` routes: one `files` part per file. */
export function portalFormData(fields: Record<string, string | undefined>, files: File[]) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) if (v !== undefined) fd.append(k, v);
  for (const f of files) fd.append("files", f, f.name);
  return fd;
}

export function useCreatePortalTicket(ws: string) {
  const qc = useQueryClient();
  const [idem] = useState(createIdempotency);
  return useMutation({
    // The server writes the subject from the first 60 characters of `message`.
    mutationFn: ({
      files = [],
      ...v
    }: {
      message: string;
      type_id?: string;
      fields?: Record<string, string | number>;
      files?: File[];
    }) => {
      // The with-files route ignores Idempotency-Key; the send button is disabled while sending.
      if (files.length > 0) {
        return api.post<{ id: string }>(
          "portal/tickets/with-files",
          portalFormData(
            {
              message: v.message,
              type_id: v.type_id,
              fields: v.fields ? JSON.stringify(v.fields) : undefined,
            },
            files,
          ),
        );
      }
      return api.post<{ id: string }>("portal/tickets", v, idem.header(JSON.stringify(v)));
    },
    meta: { silent: true },
    onSuccess: () => {
      idem.done();
      qc.invalidateQueries({ queryKey: queryKeys.portal.tickets(ws) });
    },
    onError: (e) => {
      if (clientError(e)) idem.done();
    },
  });
}

export function usePortalTicket(id: string) {
  return useQuery({
    queryKey: queryKeys.portal.ticket(id),
    queryFn: async () => {
      const raw = await api.get<PortalTicket | { ticket: PortalTicket }>(
        `portal/tickets/${seg(id)}`,
      );
      return ("ticket" in raw ? raw.ticket : raw) as PortalTicket;
    },
    retry: false,
    staleTime: 10_000,
  });
}

export function useSendPortalMessage(id: string) {
  const qc = useQueryClient();
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: ({ files = [], ...v }: { body: string; files?: File[] }) => {
      if (files.length > 0) {
        return api.post<unknown>(
          `portal/tickets/${seg(id)}/messages/with-files`,
          portalFormData({ body: v.body }, files),
        );
      }
      return api.post<unknown>(
        `portal/tickets/${seg(id)}/messages`,
        v,
        idem.header(JSON.stringify(v)),
      );
    },
    meta: { silent: true },
    onSuccess: () => {
      idem.done();
      qc.invalidateQueries({ queryKey: queryKeys.portal.ticket(id) });
    },
    onError: (e) => {
      if (clientError(e)) idem.done();
    },
  });
}

export function useRatePortalTicket(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { score: number; comment?: string }) =>
      api.post<unknown>(`portal/tickets/${seg(id)}/csat`, v),
    meta: { silent: true },
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.portal.ticket(id) }),
  });
}

/* ---------- Sharing a ticket with colleagues ---------- */

export function usePortalShares(id: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.portal.shares(id),
    queryFn: async () =>
      listOf<TicketShare>(await api.get<unknown>(`portal/tickets/${seg(id)}/shares`)),
    enabled,
    retry: false,
    staleTime: 10_000,
  });
}

/** Share with an email (or change that person's role: the same email stays one entry). */
export function useSharePortalTicket(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { email: string; role: ShareRole }) =>
      api.post<TicketShare>(`portal/tickets/${seg(id)}/shares`, v),
    meta: { silent: true },
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.portal.shares(id) }),
  });
}

/** Remove someone, or (for a colleague) leave. */
export function useRemovePortalShare(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (shareId: string) =>
      api.delete<void>(`portal/tickets/${seg(id)}/shares/${seg(shareId)}`),
    meta: { silent: true },
    onSuccess: () => qc.invalidateQueries({ queryKey: queryKeys.portal.shares(id) }),
  });
}

/* ---------- Web form ---------- */

export function usePublicForm(ws: string) {
  return useQuery({
    queryKey: queryKeys.public.form(ws),
    queryFn: async (): Promise<PublicForm> => {
      const raw = await api.get<Record<string, unknown>>(`public/${seg(ws)}/form`);
      const types = listOf<PublicType>(raw?.types ?? raw?.ticket_types).map(withFields);
      return { ...(raw as object), types } as PublicForm;
    },
    retry: false,
    staleTime: 60_000,
  });
}

/** The contact form is turned off: the server answers 404. Show links to it only otherwise. */
export function useContactFormOff(ws: string): boolean {
  const form = usePublicForm(ws);
  return form.isError && form.error instanceof ApiError && form.error.status === 404;
}

export function useSubmitPublicForm(ws: string) {
  const [idem] = useState(createIdempotency);
  return useMutation({
    mutationFn: ({
      files = [],
      ...v
    }: {
      name: string;
      email: string;
      message: string;
      type_id?: string;
      fields?: Record<string, string | number>;
      /** Spam trap: a real person never fills it, so it is always empty. */
      website: "";
      files?: File[];
    }) => {
      // Like the portal's with-files routes, no Idempotency-Key.
      if (files.length > 0) {
        return api.post<unknown>(
          `public/${seg(ws)}/form/with-files`,
          portalFormData({ ...v, fields: v.fields ? JSON.stringify(v.fields) : undefined }, files),
        );
      }
      return api.post<unknown>(`public/${seg(ws)}/form`, v, idem.header(JSON.stringify(v)));
    },
    meta: { silent: true },
    onSuccess: () => idem.done(),
    onError: (e) => {
      if (clientError(e)) idem.done();
    },
  });
}

/* ---------- Help center ---------- */

const noopSubscribe = () => () => {};

/**
 * The language to ask for: `?locale=` in the address, then the visitor's saved choice, then
 * the browser's. Empty means "the workspace default" (the API answers with it).
 */
export function useHelpLocale(): { locale: string; choose: (l: string) => void } {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const fromUrl = normalizeLocale(params.get("locale") ?? "");
  // Cookie and navigator exist only in the browser; the server render sees "" (the default).
  const saved = useSyncExternalStore(
    noopSubscribe,
    () => readLocaleCookie() || browserLocale(),
    () => "",
  );
  const locale = isValidLocale(fromUrl) ? fromUrl : saved;
  const choose = (l: string) => {
    saveLocaleCookie(l);
    const sp = new URLSearchParams(params.toString());
    sp.set("locale", l);
    router.push(`${pathname}?${sp.toString()}`);
  };
  return { locale, choose };
}

export function usePublicHelp(ws: string, q: string, locale = "") {
  return useQuery({
    queryKey: queryKeys.public.help(ws, q, locale),
    queryFn: async (): Promise<PublicHelp> => {
      const raw = await api.get<Record<string, unknown>>(`public/${seg(ws)}/articles`, {
        q,
        locale: locale || undefined,
        visitor: q ? await hashedVisitorId() : undefined,
      });
      const articles = listOf<Article>(raw?.articles ?? raw);
      let categories = listOf<ArticleCategory>(raw?.categories);
      if (categories.length === 0) {
        // No categories sent: build them from what the articles say.
        const seen = new Map<string, ArticleCategory>();
        for (const a of articles) {
          if (a.category_id && !seen.has(a.category_id))
            seen.set(a.category_id, { id: a.category_id, name: a.category_name ?? "General" });
        }
        categories = [...seen.values()];
      }
      return {
        workspace_name: (raw?.workspace_name as string | undefined) ?? null,
        categories,
        articles,
        locale: raw?.locale as string | undefined,
        default_locale: raw?.default_locale as string | undefined,
      };
    },
    retry: false,
    placeholderData: (prev) => prev,
    staleTime: 60_000,
  });
}

export function usePublicArticle(ws: string, id: string, locale = "") {
  return useQuery({
    queryKey: queryKeys.public.article(ws, id, locale),
    queryFn: async () => {
      const raw = await api.get<Record<string, unknown>>(`public/${seg(ws)}/articles/${seg(id)}`, {
        locale: locale || undefined,
      });
      const article = (raw?.article ?? raw) as Article;
      // Language facts may sit on the answer or on the article itself.
      const pick = (k: keyof Article): unknown => raw?.[k] ?? article[k];
      return {
        article,
        related: listOf<Article>(raw?.related),
        locale: pick("locale") as string | undefined,
        fallback: pick("fallback") === true,
        defaultLocale: pick("default_locale") as string | undefined,
        available: (pick("available_locales") as string[] | undefined) ?? [],
        alternates: (pick("alternates") as ArticleAlternate[] | undefined) ?? [],
      };
    },
    retry: false,
    staleTime: 60_000,
  });
}

const VISITOR_KEY = "cedesk.visitor";

/**
 * A random id for this browser (8 to 100 characters), kept so one visitor cannot vote twice.
 * Storage can be blocked; then a fresh id is made for the page and the vote still goes out.
 */
export function visitorId(): string {
  try {
    const kept = localStorage.getItem(VISITOR_KEY);
    if (kept && kept.length >= 8 && kept.length <= 100) return kept;
    const made = newId();
    localStorage.setItem(VISITOR_KEY, made);
    return made;
  } catch {
    return newId();
  }
}

/** SHA-256 hex of the visitor id, so the help-center search can count misses without the raw id. */
export async function hashedVisitorId(): Promise<string | undefined> {
  try {
    const data = new TextEncoder().encode(visitorId());
    const buf = await crypto.subtle.digest("SHA-256", data);
    return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, "0")).join("");
  } catch {
    return undefined;
  }
}

export function useVoteArticle(ws: string, id: string, locale = "") {
  return useMutation({
    mutationFn: (v: boolean | { helpful: boolean; reason?: string }) => {
      const { helpful, reason } = typeof v === "boolean" ? { helpful: v, reason: "" } : v;
      return api.post<unknown>(`public/${seg(ws)}/articles/${seg(id)}/vote`, {
        helpful,
        ...(reason?.trim() ? { reason: reason.trim().slice(0, 300) } : {}),
        visitor: visitorId(),
        ...(locale ? { locale } : {}),
      });
    },
    meta: { silent: true },
  });
}
