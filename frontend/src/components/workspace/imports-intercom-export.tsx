"use client";

import { AlertTriangle, Check, Minus } from "lucide-react";
import { useState } from "react";

import { Button, Input } from "@/components/ui/primitives";
import { ImportsUpload } from "@/components/workspace/imports-upload";
import type { Upload, UploadReport } from "@/lib/api/import-types";
import { formatDateTime } from "@/lib/utils";

export const INTERCOM_FORMAT = "intercom-cloud-export-v1";

const PROVIDED_LABEL: Record<string, string> = {
  conversations: "Conversations",
  tickets: "Tickets",
  admins: "Teammates",
  contacts: "Contacts",
  companies: "Companies",
  data_attributes: "Custom field definitions",
  teams: "Teams",
  macros: "Macros",
  articles: "Help Center articles",
  collections: "Help Center collections",
};

const rec = (v: unknown): Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
const n = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const s = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const arr = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : []);
const fmt = (v: number) => v.toLocaleString();

/** The extra counts the report may carry. Shown only when above zero. */
const ATTENTION: [string, string][] = [
  ["duplicates", "Conversations in the files more than once"],
  ["unsupported_records", "Records not supported"],
  ["unknown_authors", "Messages with an unknown author"],
  ["unknown_teams", "Unknown teams"],
  ["unknown_assignees", "Unknown assignees"],
];

/** What the server found in an Intercom export, so the Admin can check it before going on. */
export function IntercomExportReport({
  report,
  warnings,
}: {
  report: UploadReport;
  warnings: string[];
}) {
  const r = report.raw;
  const account = s(r.account) ?? report.account;
  const fromDeclared = r.account_from === "declared";
  const conversations = n(r.conversations) ?? report.counts.tickets ?? null;
  const tickets = n(r.ticket_objects);
  const incomplete = n(r.incomplete_count) ?? 0;
  const incompleteIds = arr(r.incomplete);
  const attached = n(r.attachments);
  const inExport = n(r.attachment_files);
  const missing = n(r.attachments_missing);
  const rated = n(r.rated);
  const roles = rec(r.contact_roles);
  const provided = rec(r.provided);
  const inputs = Array.isArray(r.inputs) ? (r.inputs as unknown[]).map(rec) : [];
  const first = s(r.first_at);
  const last = s(r.last_at);
  const attention = ATTENTION.filter(([k]) => (n(r[k]) ?? 0) > 0);
  const checklist = Object.keys(PROVIDED_LABEL).filter((k) => k in provided);

  return (
    <section aria-label="Export report" className="space-y-3">
      {account && (
        <p className="text-sm">
          Intercom workspace: <strong>{account}</strong>{" "}
          <span className="text-xs text-muted-foreground">
            ({fromDeclared ? "as you entered it" : "read from the files"})
          </span>
        </p>
      )}
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {conversations != null && <Stat label="Conversations" value={conversations} />}
        {tickets != null && <Stat label="Intercom tickets" value={tickets} />}
        {Object.entries(roles).map(([k, v]) =>
          typeof v === "number" ? (
            <Stat key={k} label={k === "user" ? "Users" : k === "lead" ? "Leads" : k} value={v} />
          ) : null,
        )}
        {rated != null && <Stat label="Ratings" value={rated} />}
        {Object.entries(report.counts)
          .filter(([k]) => ["contacts", "articles", "replies", "groups"].includes(k))
          .map(([k, v]) => (
            <Stat key={k} label={k[0]!.toUpperCase() + k.slice(1)} value={v} />
          ))}
      </dl>
      {(first || last) && (
        <p className="text-xs text-muted-foreground">
          Conversations from {first ? formatDateTime(first) : "—"} to{" "}
          {last ? formatDateTime(last) : "—"}
        </p>
      )}
      {attached != null && attached > 0 && (
        <p className="text-xs">
          Files: <strong>{fmt(attached)}</strong> referenced, <strong>{fmt(inExport ?? 0)}</strong>{" "}
          in the export, <strong>{fmt(missing ?? 0)}</strong> missing
        </p>
      )}

      {checklist.length > 0 && (
        <div>
          <h4 className="text-[13px] font-medium text-foreground-2">What the upload includes</h4>
          <ul className="mt-1 grid gap-1 text-sm sm:grid-cols-2">
            {checklist.map((k) => (
              <li key={k} className="flex items-center gap-2">
                {provided[k] === true ? (
                  <Check className="size-3.5 text-success" aria-label="included" />
                ) : (
                  <Minus className="size-3.5 text-muted-foreground" aria-label="not included" />
                )}
                <span className={provided[k] === true ? "" : "text-muted-foreground"}>
                  {PROVIDED_LABEL[k]}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {r.notes_found === false && (
        <Notice>
          No internal notes were found in the conversations. Intercom&apos;s export may leave them
          out: check one conversation that has a note in Intercom.
        </Notice>
      )}
      {incomplete > 0 && (
        <Notice>
          <p className="font-medium">
            {fmt(incomplete)} conversations are incomplete in the export.
          </p>
          {incompleteIds.length > 0 && (
            <details className="mt-1">
              <summary className="cursor-pointer">Show ids</summary>
              <p className="mt-1 break-words">{incompleteIds.join(", ")}</p>
            </details>
          )}
        </Notice>
      )}
      {attention.length > 0 && (
        <Notice>
          <p className="font-medium">Needs your attention</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {attention.map(([k, label]) => (
              <li key={k}>
                {label}: <strong>{fmt(n(r[k]) ?? 0)}</strong>
              </li>
            ))}
          </ul>
        </Notice>
      )}

      {inputs.length > 0 && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer font-medium text-foreground-2">Files read</summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {inputs.map((i, idx) => (
              <li key={idx}>
                {s(i.name) ?? "file"}
                {s(i.member) ? ` (${s(i.member)})` : ""}
                {s(i.kind) ? `: ${s(i.kind)}` : ""}
              </li>
            ))}
          </ul>
        </details>
      )}

      {warnings.length > 0 && (
        <div role="note" className="space-y-1 text-xs text-muted-foreground">
          {warnings.map((w) => (
            <p key={w}>{w}</p>
          ))}
        </div>
      )}
    </section>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-lg bg-surface-2 p-3">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-lg font-semibold tabular-nums">{fmt(value)}</dd>
    </div>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-warning/30 bg-warning-soft p-3 text-xs text-warning">
      <AlertTriangle className="mb-1 size-3.5" aria-hidden />
      {children}
    </div>
  );
}

/** "Upload an Intercom export": the optional workspace id, the uploader, then the report. */
export function IntercomExport({
  upload,
  onUploaded,
  onContinue,
  onUnavailable,
}: {
  upload: Upload | null;
  onUploaded: (u: Upload) => void;
  onContinue: (u: Upload) => void;
  onUnavailable: () => void;
}) {
  const [account, setAccount] = useState("");
  return (
    <div className="space-y-4">
      <div className="space-y-1 text-sm text-muted-foreground">
        <p>
          Use this when you can&apos;t or don&apos;t want to give CeDesk an Intercom token. Export
          your data from Intercom, then upload the files here. To keep CeDesk up to date with new
          replies until you switch over, use the token option instead.
        </p>
        <p>No token is needed. The files are deleted from our servers after the import.</p>
        <p>
          Upload the folder Intercom exported (as a ZIP), or its files. You can add saved API
          responses for teammates, teams, contacts, companies, macros and Help Center articles.
        </p>
        <p>
          <strong>Invite your agents first:</strong> they are matched by email. Anyone who
          isn&apos;t a member keeps their name on their messages but is not created as a user.
        </p>
      </div>
      {!upload && (
        <>
          <div>
            <label htmlFor="imp-intercom-account" className="text-[13px] font-medium">
              Intercom workspace ID (optional)
            </label>
            <Input
              id="imp-intercom-account"
              value={account}
              maxLength={64}
              onChange={(e) => setAccount(e.target.value)}
            />
            <p className="mt-1 text-xs text-muted-foreground">
              The code after <code>/apps/</code> in the address of your Intercom inbox, for example{" "}
              <code>https://app.intercom.com/a/apps/abc123/inbox</code> → <code>abc123</code>.
              Needed only if CeDesk can&apos;t read it from the files.
            </p>
          </div>
          <ImportsUpload
            source="intercom"
            format={INTERCOM_FORMAT}
            accept=".zip,.json,.jsonl,.ndjson,.csv"
            account={account}
            onComplete={onUploaded}
            onUnavailable={onUnavailable}
          />
        </>
      )}
      {upload?.report && <IntercomExportReport report={upload.report} warnings={upload.warnings} />}
      {upload && upload.connection && (
        <Button onClick={() => onContinue(upload)}>Continue to the import</Button>
      )}
    </div>
  );
}
