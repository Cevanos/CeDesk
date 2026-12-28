"use client";

import { Paperclip, X } from "lucide-react";
import { useId, useRef, useState, type ClipboardEvent, type DragEvent, type ReactNode } from "react";

import type { PortalFileLimits } from "@/lib/api/types";
import { formatBytes } from "@/lib/format";
import { cn } from "@/lib/utils";

/** The text after the last dot, lower case. Names without a dot have none. */
export function extensionOf(name: string): string {
  const i = name.lastIndexOf(".");
  return i === -1 ? "" : name.slice(i + 1).toLowerCase();
}

const extensionSet = (list: string[]) =>
  new Set(list.map((e) => e.toLowerCase().replace(/^\./, "")));

/**
 * Add `incoming` to `current` under the server's limits. Files that break a rule are left out
 * and each gets a short message. The server checks again; this only saves a round trip.
 */
export function addFiles(
  current: File[],
  incoming: File[],
  limits: PortalFileLimits,
): { files: File[]; problems: string[] } {
  const files = [...current];
  const problems: string[] = [];
  const blocked = extensionSet(limits.blocked_extensions ?? []);
  const allowed = limits.allowed_extensions && extensionSet(limits.allowed_extensions);
  let total = files.reduce((n, f) => n + f.size, 0);
  for (const f of incoming) {
    const ext = extensionOf(f.name);
    if (files.length >= limits.max_files) {
      problems.push(`You can attach up to ${limits.max_files} files. “${f.name}” was not added.`);
    } else if (f.size === 0) {
      problems.push(`“${f.name}” is empty.`);
    } else if (f.size > limits.max_file_bytes) {
      problems.push(`“${f.name}” is larger than ${formatBytes(limits.max_file_bytes)}.`);
    } else if (ext && (blocked.has(ext) || (allowed && !allowed.has(ext)))) {
      problems.push(`“${f.name}”: .${ext} files can't be attached.`);
    } else if (allowed && !ext) {
      problems.push(`“${f.name}” has no file type, so it can't be attached.`);
    } else if (total + f.size > limits.max_total_bytes) {
      problems.push(`“${f.name}” would go over ${formatBytes(limits.max_total_bytes)} in total.`);
    } else {
      files.push(f);
      total += f.size;
    }
  }
  return { files, problems };
}

/**
 * Wraps the message box: a button, drag and drop, and pasted images add files; a chip per
 * file with a remove button; the limits as a hint. Renders only `children` when files are off.
 */
export function PortalFilePicker({
  limits,
  files,
  onChange,
  serverError,
  disabled,
  children,
}: {
  /** The server's limits; null hides the picker. */
  limits: PortalFileLimits | null;
  files: File[];
  onChange: (files: File[]) => void;
  /** A refusal from the server, shown with the local messages. */
  serverError?: string | null;
  disabled?: boolean;
  children?: ReactNode;
}) {
  const inputId = useId();
  const input = useRef<HTMLInputElement>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [over, setOver] = useState(false);

  if (!limits) return <>{children}</>;

  const add = (list: File[]) => {
    if (disabled || list.length === 0) return;
    const r = addFiles(files, list, limits);
    setProblems(r.problems);
    if (r.files.length !== files.length) onChange(r.files);
  };
  const onDrop = (e: DragEvent) => {
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    setOver(false);
    add(Array.from(e.dataTransfer.files));
  };
  const onPaste = (e: ClipboardEvent) => {
    const pasted = Array.from(e.clipboardData?.files ?? []);
    if (pasted.length === 0) return; // plain text paste goes to the box as usual
    e.preventDefault();
    add(pasted);
  };
  const messages = [...(serverError ? [serverError] : []), ...problems];

  return (
    <div
      onDragOver={(e) => {
        if (disabled || !Array.from(e.dataTransfer?.types ?? []).includes("Files")) return;
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={onDrop}
      onPaste={onPaste}
      className={cn("rounded-xl", over && "ring-2 ring-primary/40")}
    >
      {children}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <input
          ref={input}
          id={inputId}
          type="file"
          multiple
          hidden
          accept={limits.allowed_extensions && [...extensionSet(limits.allowed_extensions)]
            .map((e) => `.${e}`)
            .join(",")}
          disabled={disabled}
          onChange={(e) => {
            add(Array.from(e.target.files ?? []));
            e.target.value = ""; // allow choosing the same file again
          }}
        />
        <button
          type="button"
          disabled={disabled}
          onClick={() => input.current?.click()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-2.5 py-1.5 text-xs font-medium text-foreground-2 transition-colors hover:bg-surface-2 focus-visible:ring-4 focus-visible:ring-primary/25 focus-visible:outline-none disabled:opacity-60"
        >
          <Paperclip className="size-3.5" aria-hidden /> Attach files
        </button>
        <span className="text-xs text-muted-foreground">
          Up to {limits.max_files} files, {formatBytes(limits.max_file_bytes)} each
        </span>
      </div>
      {files.length > 0 && (
        <ul className="mt-2 flex flex-wrap gap-2" aria-label="Attached files">
          {files.map((f, i) => (
            <li
              key={`${f.name}-${i}`}
              className="inline-flex max-w-full items-center gap-1.5 rounded-lg border border-border bg-surface px-2.5 py-1.5 text-xs font-medium text-foreground-2"
            >
              <Paperclip className="size-3.5 flex-none text-muted-foreground" aria-hidden />
              <span className="min-w-0 truncate">{f.name}</span>
              <span className="flex-none text-muted-foreground">{formatBytes(f.size)}</span>
              <button
                type="button"
                disabled={disabled}
                aria-label={`Remove ${f.name}`}
                onClick={() => {
                  setProblems([]);
                  onChange(files.filter((_, j) => j !== i));
                }}
                className="flex-none rounded p-0.5 text-muted-foreground hover:text-danger focus-visible:ring-2 focus-visible:ring-primary/40 focus-visible:outline-none"
              >
                <X className="size-3.5" aria-hidden />
              </button>
            </li>
          ))}
        </ul>
      )}
      <div aria-live="polite" role="status">
        {messages.length > 0 && (
          <ul className="mt-2 space-y-0.5 text-xs text-danger">
            {messages.map((m, i) => (
              <li key={i}>{m}</li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
