"use client";

import { AlertTriangle, Check, Minus } from "lucide-react";
import { useState } from "react";

import { Button, Input } from "@/components/ui/primitives";
import { ImportsUpload } from "@/components/workspace/imports-upload";
import type { Upload, UploadReport } from "@/lib/api/import-types";
import { formatDateTime } from "@/lib/utils";

export const GORGIAS_FORMAT = "gorgias-export-v1";

const PROVIDED_LABEL: Record<string, string> = {
  tickets: "Tickets",
  customers: "Customers",
  messages: "Messages",
  notes: "Internal notes",
  attachments: "Attachments",
  teams: "Teams",
  macros: "Macros",
  articles: "Help Center articles",
  agents: "Agents",
  field_definitions: "Custom field definitions",
  rules: "Rules and automations",
  sla: "SLA policies",
};

const rec = (v: unknown): Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
const n = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const s = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const list = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : []);
const fmt = (v: number) => v.toLocaleString();

/** Count rows shown only when above zero: [key, label]. */
const LEFT_OUT: [string, string][] = [
  ["direction_unknown", "Messages with an unknown direction"],
  ["visibility_unknown", "Messages that may or may not be internal"],
  ["without_id", "Messages without an id"],
  ["without_text", "Messages without text"],
];

const ATTENTION: [string, string][] = [
  ["duplicates", "Tickets in the files more than once"],
  ["rows_without_ticket_id", "Rows without a ticket id"],
  ["tickets_without_customer_email", "Tickets without a customer email"],
  ["message_duplicates", "Messages in the files more than once"],
  ["messages_without_time", "Messages without a time"],
  ["attachments_missing", "Attachments not found in the upload"],
  ["customer_duplicates", "Customers in the files more than once"],
  ["customers_without_id_or_email", "Customers without an id or email"],
  ["macro_duplicates", "Macros in the files more than once"],
  ["macros_without_id", "Macros without an id"],
  ["macros_without_text", "Macros without text"],
  ["macros_with_tags_not_kept", "Macros whose tags are not kept"],
  ["macros_with_actions_not_imported", "Macros whose actions are not imported"],
  ["articles_without_id", "Help Center articles without an id"],
  ["field_definitions_other_object", "Fields that belong to another object"],
  ["message_texts_quarantined", "Message texts held back"],
];

/** What the server found in a Gorgias export, so the Admin can check it before going on. */
export function GorgiasExportReport({
  report,
  warnings,
  problems = [],
}: {
  report: UploadReport;
  warnings: string[];
  problems?: Upload["problems"];
}) {
  const r = report.raw;
  const coverage = s(r.coverage);
  const provided = rec(r.provided);
  const byKind = rec(r.messages_by_kind);
  const leftOut = rec(r.messages_left_out);
  const conflicts = list(r.field_definition_conflicts);
  const fields = list(r.fields);
  const unused = list(r.unused);
  const agentList = list(r.agent_list);
  const roles = rec(r.agent_roles);
  const integrations = rec(r.integration_types);
  const missing = Object.keys(PROVIDED_LABEL).filter((k) => provided[k] !== true);
  const first = s(r.first_at);
  const last = s(r.last_at);
  const hasMessages = coverage === "messages";
  const attention = ATTENTION.filter(([k]) => n(r[k]) > 0);
  const left = LEFT_OUT.filter(([k]) => n(leftOut[k]) > 0);

  return (
    <section aria-label="Export report" className="space-y-3">
      {problems.length > 0 && (
        <Notice tone="error">
          <p className="font-medium">These files can&apos;t be imported</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {problems.map((p, i) => (
              <li key={i}>
                {p.file}
                {p.member ? ` (${p.member})` : ""}: {p.reason}
              </li>
            ))}
          </ul>
        </Notice>
      )}

      <p className="text-sm">
        {coverage === "no_tickets" ? (
          <strong>No tickets in these files.</strong>
        ) : hasMessages ? (
          <strong>Tickets with their messages (not guaranteed to be a full history).</strong>
        ) : (
          <strong>Ticket details only: no messages.</strong>
        )}
      </p>

      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Tickets" value={n(r.tickets)} />
        <Stat label="Customers" value={n(r.customers)} />
        {hasMessages && <Stat label="Messages" value={n(r.messages_imported)} />}
        {hasMessages && <Stat label="Internal notes" value={n(r.notes_imported)} />}
        {n(r.macros) > 0 && <Stat label="Macros" value={n(r.macros)} />}
        {n(r.articles) > 0 && <Stat label="Articles (drafts)" value={n(r.articles)} />}
        {n(r.attachments_imported) > 0 && (
          <Stat label="Attachments" value={n(r.attachments_imported)} />
        )}
        {n(r.agents) > 0 && <Stat label="Agents" value={n(r.agents)} />}
      </dl>

      {(first || last) && (
        <p className="text-xs text-muted-foreground">
          Tickets from {first ? formatDateTime(first) : "—"} to {last ? formatDateTime(last) : "—"}
          {r.dates_timezone_assumed === true && " (time zone assumed: the files don't say)"}
        </p>
      )}

      {hasMessages && (
        <div className="space-y-1 text-xs">
          <p>
            Messages in the export: <strong>{fmt(n(r.messages_in_export))}</strong>. Imported:{" "}
            <strong>{fmt(n(r.messages_imported))}</strong>
            {Object.keys(byKind).length > 0 && (
              <>
                {" ("}
                {Object.entries(byKind)
                  .map(([k, v]) => `${fmt(n(v))} ${k}`)
                  .join(", ")}
                {")"}
              </>
            )}
            . Tickets with messages: <strong>{fmt(n(r.tickets_with_messages))}</strong>.
          </p>
          {n(r.attachments_linked) > 0 && (
            <p>
              <strong>{fmt(n(r.attachments_linked))}</strong> attachments are only links in the
              files. CeDesk keeps the links and never downloads them.
            </p>
          )}
        </div>
      )}

      <div>
        <h4 className="text-[13px] font-medium text-foreground-2">What the upload includes</h4>
        <ul className="mt-1 grid gap-1 text-sm sm:grid-cols-2">
          {Object.keys(PROVIDED_LABEL).map((k) => (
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
        {missing.length > 0 && (
          <p className="mt-1 text-xs text-muted-foreground">
            Not in the files: {missing.map((k) => PROVIDED_LABEL[k]!.toLowerCase()).join(", ")}.
          </p>
        )}
      </div>

      {left.length > 0 && (
        <Notice>
          <p className="font-medium">Messages left out</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {left.map(([k, label]) => (
              <li key={k}>
                {label}: <strong>{fmt(n(leftOut[k]))}</strong>
              </li>
            ))}
          </ul>
        </Notice>
      )}
      {attention.length > 0 && (
        <Notice>
          <p className="font-medium">Needs your attention</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {attention.map(([k, label]) => (
              <li key={k}>
                {label}: <strong>{fmt(n(r[k]))}</strong>
              </li>
            ))}
          </ul>
        </Notice>
      )}
      {conflicts.length > 0 && (
        <Notice>
          <p className="font-medium">Custom fields defined more than once</p>
          <p className="mt-1 break-words">{conflicts.join(", ")}</p>
        </Notice>
      )}

      {n(r.articles) > 0 && (
        <p className="text-xs text-muted-foreground">
          Help Center articles arrive as <strong>drafts</strong>
          {n(r.articles_published_in_gorgias) > 0 &&
            ` (${fmt(n(r.articles_published_in_gorgias))} were published in Gorgias)`}
          . Review and publish them in the Help Center after the import.
        </p>
      )}
      {n(r.agents) > 0 && (
        <p className="text-xs text-muted-foreground">
          {agentList.length > 0 && <>Agents: {agentList.join(", ")}. </>}
          {Object.keys(roles).length > 0 && (
            <>
              (
              {Object.entries(roles)
                .map(([k, v]) => `${fmt(n(v))} ${k}`)
                .join(", ")}
              ){" "}
            </>
          )}
          Agents keep their names on tickets, but no CeDesk users are created. Invite them first.
        </p>
      )}
      {n(r.integrations) > 0 && (
        <p className="text-xs text-muted-foreground">
          {fmt(n(r.integrations))} integrations are listed
          {Object.keys(integrations).length > 0 &&
            ` (${Object.entries(integrations)
              .map(([k, v]) => `${fmt(n(v))} ${k}`)
              .join(", ")})`}
          . They are not connected: reconnect them in CeDesk.
        </p>
      )}
      {fields.length > 0 && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer font-medium text-foreground-2">
            Ticket fields found ({fields.length})
          </summary>
          <p className="mt-1 break-words">{fields.join(", ")}</p>
        </details>
      )}
      {unused.length > 0 && (
        <Notice>
          <p className="font-medium">Files not read</p>
          <p className="mt-1 break-words">{unused.join(", ")}</p>
        </Notice>
      )}

      <div className="text-xs text-muted-foreground">
        <p className="font-medium text-foreground-2">Not migrated</p>
        <p>
          Teams; rules, automations and SLA policies (recreate by hand); macro actions;
          integrations; CeDesk users for Gorgias agents
          {!hasMessages && "; conversations, internal notes, attachments and Help Center"}.
        </p>
      </div>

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

function Notice({
  children,
  tone = "warning",
}: {
  children: React.ReactNode;
  tone?: "warning" | "error";
}) {
  return (
    <div
      className={
        tone === "error"
          ? "rounded-lg border border-danger/30 bg-danger-soft p-3 text-xs text-danger"
          : "rounded-lg border border-warning/30 bg-warning-soft p-3 text-xs text-warning"
      }
    >
      <AlertTriangle className="mb-1 size-3.5" aria-hidden />
      {children}
    </div>
  );
}

/** "Upload Gorgias files": help text, the optional subdomain, the uploader, then the report. */
export function GorgiasExport({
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
      <div className="space-y-2 text-sm text-muted-foreground">
        <p>
          No API key is needed. Upload the files you export from Gorgias; they are deleted from our
          servers after the import. File names don&apos;t matter: CeDesk recognises files by their
          columns. You can mix the kinds below in one upload.
        </p>
        <ul className="list-disc space-y-0.5 pl-5 text-xs">
          <li>
            <strong>Ticket view export:</strong> open a view, select all, More, Export tickets (the
            link is emailed and valid for 14 days).
          </li>
          <li>
            <strong>Analytics export</strong> (optional): Analytics, a metric, Export.
          </li>
          <li>
            <strong>Macros:</strong> Settings, Productivity, Macros, Export Macros as CSV.
          </li>
          <li>
            <strong>
              Custom export <span className="rounded bg-warning-soft px-1 text-warning">Beta</span>
            </strong>
            : the files Gorgias Support sends on request, as they are (CSV files or one ZIP). Keep
            attachment files inside the ZIP: CeDesk never downloads attachment links. Messages,
            notes, customers, articles and more come from this one.
          </li>
        </ul>
        <p className="text-xs">
          Ticket exports alone hold ticket details, customers, ratings and macros, but{" "}
          <strong>no messages</strong>, so this is not a full history. The custom export layout
          isn&apos;t published by Gorgias and has only been tested on sample files.
        </p>
        <p>
          <strong>Invite your agents first:</strong> they keep their names on tickets, but no CeDesk
          users are created.
        </p>
      </div>
      {!upload && (
        <>
          <div>
            <label htmlFor="imp-gorgias-account" className="text-[13px] font-medium">
              Gorgias subdomain (needed if no file has ticket links)
            </label>
            <Input
              id="imp-gorgias-account"
              value={account}
              maxLength={64}
              placeholder="acme"
              onChange={(e) => setAccount(e.target.value)}
            />
            <p className="mt-1 text-xs text-muted-foreground">
              <code>acme</code> for <code>acme.gorgias.com</code>. Required when you upload only
              macros or only customers. One Gorgias account per CeDesk workspace.
            </p>
          </div>
          <ImportsUpload
            source="gorgias"
            format={GORGIAS_FORMAT}
            accept=".zip,.csv"
            account={account}
            onComplete={onUploaded}
            onUnavailable={onUnavailable}
          />
        </>
      )}
      {upload?.report && (
        <GorgiasExportReport
          report={upload.report}
          warnings={upload.warnings}
          problems={upload.problems}
        />
      )}
      {upload && upload.connection && (
        <Button onClick={() => onContinue(upload)}>Continue to the import</Button>
      )}
    </div>
  );
}
