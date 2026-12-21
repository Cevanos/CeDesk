"use client";

import { AlertTriangle } from "lucide-react";

import { Button } from "@/components/ui/primitives";
import { ImportsUpload } from "@/components/workspace/imports-upload";
import type { Upload, UploadReport } from "@/lib/api/import-types";
import { formatDateTime } from "@/lib/utils";

export const ZENDESK_FORMAT = "zendesk-export-v1";

const COUNT_LABEL: [string, string][] = [
  ["tickets", "Tickets"],
  ["comments", "Comments"],
  ["public_comments", "Public replies"],
  ["private_notes", "Private notes"],
  ["users", "Users"],
  ["end_users", "Customers"],
  ["agents", "Agents"],
  ["organizations", "Organisations"],
  ["groups", "Groups"],
  ["tags", "Tags"],
  ["custom_fields_used", "Custom fields used"],
  ["field_definitions", "Field definitions"],
  ["attachments", "Attachments"],
];

const ATTENTION_LABEL: [string, string][] = [
  ["attachments_not_copyable", "Attachments that can't be copied"],
  ["deleted_tickets", "Deleted tickets"],
  ["duplicate_tickets", "Duplicate tickets"],
  ["unsupported_records", "Records not supported"],
  ["missing_users", "Users missing from the export"],
  ["missing_organizations", "Organisations missing from the export"],
  ["unknown_authors", "Messages with an unknown author"],
];

const ShowList = ({ title, items }: { title: string; items: string[] }) =>
  items.length ? (
    <p className="text-xs">
      <span className="font-medium text-foreground-2">{title}: </span>
      {items.join(", ")}
    </p>
  ) : null;

/** What the server found in the export, so the Admin can check it before going on. */
export function ZendeskExportReport({ report }: { report: UploadReport }) {
  const attention = ATTENTION_LABEL.filter(([k]) => (report.attention[k] ?? 0) > 0);
  const counts = COUNT_LABEL.filter(([k]) => k in report.counts);
  return (
    <section aria-label="Export report" className="space-y-3">
      {report.account && (
        <p className="text-sm">
          Zendesk account: <strong>{report.account}</strong>{" "}
          <span className="text-xs text-muted-foreground">Check it is the right one.</span>
        </p>
      )}
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {counts.map(([k, label]) => (
          <div key={k} className="rounded-lg bg-surface-2 p-3">
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="text-lg font-semibold tabular-nums">
              {(report.counts[k] ?? 0).toLocaleString()}
            </dd>
          </div>
        ))}
      </dl>
      {(report.first_created_at || report.last_created_at) && (
        <p className="text-xs text-muted-foreground">
          Tickets from {report.first_created_at ? formatDateTime(report.first_created_at) : "—"} to{" "}
          {report.last_created_at ? formatDateTime(report.last_created_at) : "—"}
        </p>
      )}
      <ShowList title="Statuses" items={report.statuses} />
      <ShowList title="Priorities" items={report.priorities} />
      <ShowList title="Channels" items={report.channels} />

      {attention.length > 0 && (
        <div className="rounded-lg border border-warning/30 bg-warning-soft p-3 text-xs text-warning">
          <p className="flex items-center gap-2 font-medium">
            <AlertTriangle className="size-3.5" aria-hidden /> Needs your attention
          </p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {attention.map(([k, label]) => (
              <li key={k}>
                {label}: <strong>{(report.attention[k] ?? 0).toLocaleString()}</strong>
              </li>
            ))}
          </ul>
        </div>
      )}
      {report.incomplete.comments_absent > 0 && (
        <div className="rounded-lg border border-warning/30 bg-warning-soft p-3 text-xs text-warning">
          <p className="font-medium">
            {report.incomplete.comments_absent.toLocaleString()} tickets will be imported with their
            description only.
          </p>
          <p className="mt-1">
            Zendesk leaves out the comments of tickets over 1 MB.
            {report.incomplete.ticket_ids.length > 0 &&
              ` First ${report.incomplete.ticket_ids.length}: ${report.incomplete.ticket_ids.join(", ")}`}
          </p>
        </div>
      )}
      {report.warnings.length > 0 && (
        <ul className="space-y-1 text-xs text-muted-foreground">
          {report.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** "Upload a Zendesk export": what to download, the uploader, then the report. */
export function ZendeskExport({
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
  return (
    <div className="space-y-4">
      <div className="space-y-1 text-sm text-muted-foreground">
        <p>
          In Zendesk, go to <strong>Admin Center › Account › Tools › Reports</strong> and export
          your data (tickets, users, organisations and groups). Zendesk emails you the files. Upload
          them here as they are: the ZIP, or the JSON files.
        </p>
        <p>No API key is needed. The files are deleted from our servers after the import.</p>
      </div>
      {!upload && (
        <ImportsUpload
          source="zendesk"
          format={ZENDESK_FORMAT}
          accept=".zip,.json,.jsonl,.ndjson,.csv"
          onComplete={onUploaded}
          onUnavailable={onUnavailable}
        />
      )}
      {upload?.report && <ZendeskExportReport report={upload.report} />}
      {upload && upload.connection && (
        <Button onClick={() => onContinue(upload)}>Continue to the import</Button>
      )}
    </div>
  );
}
