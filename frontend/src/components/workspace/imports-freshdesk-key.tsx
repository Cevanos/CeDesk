"use client";

import { AlertTriangle, CheckCircle2, XCircle } from "lucide-react";

import type { ConnectionInfo } from "@/lib/api/import-types";

export const AREA_LABEL: Record<string, string> = {
  tickets: "Tickets",
  archived_tickets: "Archived tickets",
  contacts: "Contacts",
  companies: "Companies",
  agents: "Agents",
  groups: "Groups",
  knowledge_base: "Knowledge base",
  canned_responses: "Saved replies",
  ticket_fields: "Ticket fields",
  contact_fields: "Contact fields",
  company_fields: "Company fields",
};

/** What the key Freshdesk accepted can do: its kind, admin rights and the readable areas. */
export function FreshdeskKeyInfo({ c }: { c: ConnectionInfo }) {
  if (!c.credential_kind && c.permissions.length === 0 && c.credential_notes.length === 0)
    return null;
  const refused = c.permissions.filter((p) => !p.readable);
  return (
    <section aria-label="About this key" className="space-y-2 rounded-xl bg-surface-2 p-3 text-sm">
      {c.credential_kind === "service_account" && (
        <p className="flex items-center gap-2 text-success">
          <CheckCircle2 className="size-4" aria-hidden /> Service account (recommended)
        </p>
      )}
      {c.credential_kind === "agent" && (
        <p className="flex items-center gap-2 text-warning">
          <AlertTriangle className="size-4" aria-hidden /> This is a person&apos;s key: not
          recommended
        </p>
      )}
      {c.credential_kind === "unknown" && (
        <p className="text-muted-foreground">We couldn&apos;t tell what kind of key this is.</p>
      )}
      {c.credential_admin && (
        <p className="flex items-center gap-2 text-warning">
          <AlertTriangle className="size-4" aria-hidden /> This key has administrator rights
        </p>
      )}
      {c.permissions.length > 0 && (
        <ul className="grid gap-1 sm:grid-cols-2">
          {c.permissions.map((p) => (
            <li key={p.area} className="flex items-center gap-2">
              {p.readable ? (
                <CheckCircle2 className="size-4 text-success" aria-hidden />
              ) : (
                <XCircle className="size-4 text-danger" aria-hidden />
              )}
              <span>{AREA_LABEL[p.area] ?? p.area.replace(/_/g, " ")}</span>
              <span className="sr-only">{p.readable ? "readable" : "refused"}</span>
            </li>
          ))}
        </ul>
      )}
      {refused.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Refused areas are not imported. Give the key more permission in Freshdesk, then send the
          new key with Update credentials.
        </p>
      )}
      {c.credential_notes.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-5 text-xs text-muted-foreground">
          {c.credential_notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
    </section>
  );
}
