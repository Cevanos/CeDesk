"use client";

import { Download, ListChecks, MailPlus, MoreHorizontal, Scissors } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { Dialog, MenuItem, Popover } from "@/components/ui/overlay";
import { Button, Input } from "@/components/ui/primitives";
import { useExportCaseFile, useSendTranscript, type CaseFileMode } from "@/hooks/use-inbox-tools";
import { useAutomationAccess } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import { apiMessage } from "@/lib/api/messages";
import type { Ticket } from "@/lib/api/types";
import { bind, fieldError, useFormik, yup } from "@/lib/forms";

/**
 * The ticket page "…" menu. The transcript item needs the right to send transcripts and change
 * the ticket (`canTranscript`); "Automation runs" needs the Settings right.
 */
export function TicketMoreMenu({
  ticket,
  canTranscript = true,
  canExportShareable = false,
  canExportInternal = false,
  onSplit,
}: {
  ticket: Pick<Ticket, "id" | "contact">;
  canTranscript?: boolean;
  canExportShareable?: boolean;
  canExportInternal?: boolean;
  /** Starts split selection mode. Omit when the person may not split this ticket. */
  onSplit?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const automation = useAutomationAccess();
  return (
    <>
      <Popover
        className="w-56"
        trigger={({ props }) => (
          <Button variant="outline" size="icon" aria-label="More actions" {...props}>
            <MoreHorizontal className="size-4" />
          </Button>
        )}
      >
        {(close) => (
          <>
            {canTranscript && (
              <MenuItem
                onClick={() => {
                  close();
                  setOpen(true);
                }}
              >
                <MailPlus className="size-4" aria-hidden /> Email transcript
              </MenuItem>
            )}
            {(canExportShareable || canExportInternal) && (
              <MenuItem
                onClick={() => {
                  close();
                  setExporting(true);
                }}
              >
                <Download className="size-4" aria-hidden /> Export case file
              </MenuItem>
            )}
            {onSplit && (
              <MenuItem
                onClick={() => {
                  close();
                  onSplit();
                }}
              >
                <Scissors className="size-4" aria-hidden /> Split ticket
              </MenuItem>
            )}
            {automation.settings && (
              <Link
                role="menuitem"
                href={`/settings/automation/log?ticket_id=${ticket.id}`}
                onClick={close}
                className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm text-foreground-2 transition-colors hover:bg-surface-2"
              >
                <ListChecks className="size-4" aria-hidden /> Automation runs
              </Link>
            )}
          </>
        )}
      </Popover>
      {open && <TranscriptDialog ticket={ticket} onClose={() => setOpen(false)} />}
      {exporting && (
        <CaseFileDialog
          ticketId={ticket.id}
          canShareable={canExportShareable}
          canInternal={canExportInternal}
          onClose={() => setExporting(false)}
        />
      )}
    </>
  );
}

function CaseFileDialog({
  ticketId,
  canShareable,
  canInternal,
  onClose,
}: {
  ticketId: string;
  canShareable: boolean;
  canInternal: boolean;
  onClose: () => void;
}) {
  const exportFile = useExportCaseFile(ticketId);
  const [mode, setMode] = useState<CaseFileMode>(canShareable ? "shareable" : "internal");
  const [files, setFiles] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const options: { value: CaseFileMode; label: string; hint: string; allowed: boolean }[] = [
    {
      value: "shareable",
      label: "Shareable",
      hint: "Public messages and their files only.",
      allowed: canShareable,
    },
    {
      value: "internal",
      label: "Internal",
      hint: "Everything: notes, tasks, time, approvals, links, SLA, rating and side conversations.",
      allowed: canInternal,
    },
  ];
  return (
    <Dialog
      open
      onClose={onClose}
      title="Export case file"
      description="Downloads a ZIP with a printable case.html, case.json, a manifest and the files."
    >
      <form
        noValidate
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          setError(null);
          exportFile.mutate(
            { mode, include_files: files },
            {
              onSuccess: () => {
                toast.success("Case file downloaded", {
                  description: files
                    ? "Check manifest.json inside for any files that were left out."
                    : undefined,
                });
                onClose();
              },
              onError: (err) => setError(apiMessage(err)),
            },
          );
        }}
      >
        <fieldset className="space-y-2">
          <legend className="sr-only">Mode</legend>
          {options
            .filter((o) => o.allowed)
            .map((o) => (
              <label key={o.value} className="flex items-start gap-2.5 text-sm">
                <input
                  type="radio"
                  name="case-file-mode"
                  className="mt-0.5 accent-[var(--primary)]"
                  checked={mode === o.value}
                  onChange={() => setMode(o.value)}
                />
                <span>
                  {o.label}
                  <span className="block text-xs text-muted-foreground">{o.hint}</span>
                </span>
              </label>
            ))}
        </fieldset>
        <label className="flex items-center gap-2.5 text-sm">
          <input
            type="checkbox"
            className="accent-[var(--primary)]"
            checked={files}
            onChange={(e) => setFiles(e.target.checked)}
          />
          Include files
        </label>
        {error && (
          <p
            role="alert"
            className="rounded-lg border border-danger/25 bg-danger-soft px-3 py-2 text-sm text-danger"
          >
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={exportFile.isPending}>
            Download
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function TranscriptDialog({
  ticket,
  onClose,
}: {
  ticket: Pick<Ticket, "id" | "contact">;
  onClose: () => void;
}) {
  const customerEmail = ticket.contact?.email ?? "";
  const send = useSendTranscript(ticket.id);
  const [error, setError] = useState<{ message: string; settings?: boolean } | null>(null);
  const form = useFormik<{ mode: "customer" | "other"; to: string }>({
    initialValues: { mode: customerEmail ? "customer" : "other", to: "" },
    validationSchema: yup.object({
      to: yup.string().when("mode", {
        is: "other",
        then: (x) =>
          x.trim().required("Enter an email address.").email("Enter a valid email address."),
      }),
    }),
    onSubmit: (v) => {
      setError(null);
      const address = v.to.trim();
      send.mutate(v.mode === "other" ? address : undefined, {
        onSuccess: (r) => {
          const n = r.messages;
          toast.success(`Transcript sent to ${r.to} (${n} ${n === 1 ? "message" : "messages"})`);
          onClose();
        },
        onError: (err) => {
          const message = apiMessage(err);
          if (err instanceof ApiError) {
            // A chat customer has no address: switch to typing one.
            if (err.status === 422 && /no email address/i.test(message))
              void form.setFieldValue("mode", "other");
            // No support address yet: the fix is in Settings › Email.
            if (err.status === 409 && /settings/i.test(message)) {
              return setError({ message, settings: true });
            }
          }
          setError({ message });
        },
      });
    },
  });
  const mode = form.values.mode;
  const setMode = (m: "customer" | "other") => void form.setFieldValue("mode", m);
  const fieldMsg = mode === "other" ? fieldError(form, "to") : undefined;

  return (
    <Dialog
      open
      onClose={onClose}
      title="Email transcript"
      description="Sends the conversation the customer saw. Private notes and system lines are left out."
    >
      <form onSubmit={form.handleSubmit} noValidate className="space-y-3">
        <fieldset className="space-y-2">
          <legend className="sr-only">Send to</legend>
          <label className="flex items-start gap-2.5 text-sm">
            <input
              type="radio"
              name="transcript-to"
              className="mt-0.5 accent-[var(--primary)]"
              checked={mode === "customer"}
              disabled={!customerEmail}
              onChange={() => setMode("customer")}
            />
            <span>
              To the customer
              {customerEmail ? (
                <span className="text-muted-foreground"> ({customerEmail})</span>
              ) : (
                <span className="block text-xs text-muted-foreground">
                  This customer has no email address.
                </span>
              )}
            </span>
          </label>
          <label className="flex items-start gap-2.5 text-sm">
            <input
              type="radio"
              name="transcript-to"
              className="mt-0.5 accent-[var(--primary)]"
              checked={mode === "other"}
              onChange={() => setMode("other")}
            />
            <span>To another address</span>
          </label>
        </fieldset>
        {mode === "other" && (
          <Input
            type="email"
            aria-label="Email address"
            placeholder="name@example.com"
            {...bind(form, "to")}
            aria-invalid={error || fieldMsg ? true : undefined}
          />
        )}
        {fieldMsg && !error && (
          <p role="alert" className="text-xs text-danger">
            {fieldMsg}
          </p>
        )}
        {error && (
          <p
            role="alert"
            className="rounded-lg border border-danger/25 bg-danger-soft px-3 py-2 text-sm text-danger"
          >
            {error.message}
            {error.settings && (
              <>
                {" "}
                <Link href="/settings/email" className="font-medium underline">
                  Open Settings › Email
                </Link>
              </>
            )}
          </p>
        )}
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={send.isPending}>
            Send
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
