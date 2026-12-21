"use client";

import { AlertTriangle, CheckCircle2, FileUp, Loader2, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/primitives";
import { FormError } from "@/components/workspace/list-shared";
import { useAbandonUpload, useCompleteUpload, useStartUpload } from "@/hooks/use-workspace";
import { ApiError } from "@/lib/api/client";
import type { Upload } from "@/lib/api/import-types";
import {
  filesMatch,
  getUpload,
  inUploadOrder,
  InsecureContextError,
  loadResume,
  saveResume,
  sendMissingParts,
} from "@/lib/import-upload";

const POLL_MS = 7_000;
const mb = (n: number) => `${(n / 1024 / 1024).toFixed(n < 1024 * 1024 ? 2 : 1)} MB`;

const noUploads = (e: unknown) => e instanceof ApiError && e.status === 404;
/** Say what happened in the server's own words, except for the flag being off. */
export function uploadErrorMessage(e: unknown): string {
  if (e instanceof InsecureContextError) return e.message;
  if (noUploads(e)) return "Uploads aren't available on this server.";
  if (e instanceof ApiError) {
    if (e.status === 413)
      return "A part was larger than the server allows. Reload the page and try again.";
    return e.message || e.userMessage;
  }
  return "The upload failed.";
}

type Phase = "pick" | "sending" | "checking" | "done";

/**
 * Chunked, resumable upload. The server decides the part size; this sends the parts that
 * are missing, then asks the server to check the files. After a reload the Admin picks
 * the same files again and only the missing parts go.
 */
export function ImportsUpload({
  source,
  format,
  accept,
  account,
  onComplete,
  onUnavailable,
}: {
  source: string;
  format: string;
  accept?: string;
  /** Intercom: the workspace id the Admin typed, when the files don't say. */
  account?: string;
  onComplete: (upload: Upload) => void;
  /** The server refused to start an upload ("isn't available"): let the caller hide the mode. */
  onUnavailable?: () => void;
}) {
  const start = useStartUpload();
  const abandon = useAbandonUpload();
  const [upload, setUpload] = useState<Upload | null>(null);
  const [picked, setPicked] = useState<File[]>([]);
  const [phase, setPhase] = useState<Phase>("pick");
  const [error, setError] = useState<string | null>(null);
  const [resuming, setResuming] = useState<Upload | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const complete = useCompleteUpload(upload?.id ?? "");
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  // An upload that was started before a reload can be picked up again.
  useEffect(() => {
    const saved = loadResume();
    if (!saved) return;
    getUpload(saved.id)
      .then((u) => {
        // Another source's waiting upload is not ours: show nothing and leave it alone.
        if (u.state === "receiving") {
          if (alive.current && u.source === source) setResuming(u);
        } else saveResume(null);
      })
      .catch(() => saveResume(null));
  }, [source]);

  const total = (u: Upload) => u.files.reduce((a, f) => a + f.parts, 0);
  const got = (u: Upload) => u.files.reduce((a, f) => a + f.received.length, 0);

  const finish = (u: Upload) => {
    saveResume(null);
    setUpload(u);
    setPhase("done");
    onComplete(u);
  };

  const poll = async (id: string) => {
    for (;;) {
      await new Promise((r) => setTimeout(r, POLL_MS));
      if (!alive.current) return;
      const u = await getUpload(id);
      setUpload(u);
      if (u.state === "complete") return finish(u);
      if (u.state !== "checking") {
        setPhase("pick");
        return;
      }
    }
  };

  const complete_ = async (u: Upload, accept?: string[]) => {
    try {
      const done = await complete.mutateAsync(accept);
      setUpload(done);
      if (done.state === "complete") return finish(done);
      if (done.state === "checking") {
        setPhase("checking");
        return await poll(done.id);
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 422) {
        // The files have problems: the list is on the upload.
        setUpload(await getUpload(u.id));
        setError(null);
        setPhase("pick");
        return;
      }
      throw e;
    }
  };

  const run = async (u: Upload, files: File[]) => {
    setError(null);
    setPhase("sending");
    setUpload(u);
    try {
      await sendMissingParts(u, files, (i, n) =>
        setUpload((cur) =>
          cur
            ? {
                ...cur,
                files: cur.files.map((f, j) =>
                  j === i && !f.received.includes(n) ? { ...f, received: [...f.received, n] } : f,
                ),
              }
            : cur,
        ),
      );
      await complete_(u);
    } catch (e) {
      setError(uploadErrorMessage(e));
      setPhase("pick");
    }
  };

  const begin = () => {
    if (picked.length === 0) return setError("Choose your files first.");
    setError(null);
    if (resuming) {
      if (!filesMatch(resuming, picked))
        return setError("Those aren't the same files as before. Pick the original files.");
      return void run(resuming, inUploadOrder(resuming, picked)).then(() => setResuming(null));
    }
    start.mutate(
      {
        source,
        format,
        files: picked.map((f) => ({ name: f.name, size: f.size })),
        ...(account?.trim() ? { account: account.trim() } : {}),
      },
      {
        onSuccess: (u) => {
          saveResume({
            id: u.id,
            source: u.source,
            files: picked.map((f) => ({ name: f.name, size: f.size })),
          });
          void run(u, inUploadOrder(u, picked));
        },
        onError: (e) => {
          if (e instanceof ApiError && e.status === 422 && /available/i.test(e.message))
            onUnavailable?.();
          setError(uploadErrorMessage(e));
        },
      },
    );
  };

  // Continue past the problems the server says can be accepted.
  const keepAsLinks = async (u: Upload) => {
    const codes = [
      ...new Set(u.problems.flatMap((p) => (p.acceptable && p.code ? [p.code] : []))),
    ].slice(0, 10);
    setError(null);
    setPhase("checking");
    try {
      await complete_(u, codes);
    } catch (e) {
      setError(uploadErrorMessage(e));
      setPhase("pick");
    }
  };

  const discard = (id: string) => {
    abandon.mutate(id, {
      onSettled: () => {
        saveResume(null);
        setUpload(null);
        setResuming(null);
        setPicked([]);
        setPhase("pick");
        setError(null);
        if (input.current) input.current.value = "";
      },
    });
  };

  const busy = phase === "sending" || phase === "checking";
  const shown = upload ?? resuming;

  return (
    <div className="space-y-3">
      {resuming && phase === "pick" && (
        <p
          role="note"
          className="flex gap-2 rounded-lg border border-warning/30 bg-warning-soft px-3 py-2 text-xs text-warning"
        >
          <RotateCcw className="mt-0.5 size-3.5 flex-none" aria-hidden />
          <span>
            An upload was started but not finished ({got(resuming)} of {total(resuming)} parts
            sent). Pick the same files again to carry on, or start over.
          </span>
        </p>
      )}

      {phase !== "done" && (
        <input
          ref={input}
          type="file"
          multiple
          accept={accept}
          disabled={busy}
          aria-label="Files to upload"
          className="block w-full text-sm file:mr-3 file:rounded-lg file:border file:border-border file:bg-surface-2 file:px-3 file:py-1.5 file:text-sm file:font-medium"
          onChange={(e) => {
            setPicked(Array.from(e.target.files ?? []));
            setError(null);
          }}
        />
      )}

      {shown && (
        <ul className="divide-y divide-border rounded-lg border border-border text-sm">
          {shown.files.map((f, i) => {
            const pct = f.parts ? Math.round((f.received.length / f.parts) * 100) : 0;
            return (
              <li key={`${f.name}-${i}`} className="space-y-1 px-3 py-2">
                <div className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate">{f.name}</span>
                  <span className="text-xs text-muted-foreground">{mb(f.size)}</span>
                  {f.kind && (
                    <span className="rounded bg-surface-2 px-1.5 py-0.5 text-xs">{f.kind}</span>
                  )}
                </div>
                {phase !== "done" && (
                  <div
                    role="progressbar"
                    aria-label={`${f.name} progress`}
                    aria-valuenow={pct}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    className="h-1.5 overflow-hidden rounded-full bg-surface-2"
                  >
                    <div
                      className="h-full bg-primary transition-all"
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {phase === "checking" && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground" aria-live="polite">
          <Loader2 className="size-4 animate-spin" aria-hidden /> Checking your files…
        </p>
      )}
      {phase === "done" && (
        <p className="flex items-center gap-2 text-sm text-success" aria-live="polite">
          <CheckCircle2 className="size-4" aria-hidden /> Files checked.
        </p>
      )}

      {upload && upload.problems.length > 0 && (
        <div role="alert" className="rounded-lg border border-danger/30 bg-danger-soft p-3 text-xs">
          <p className="flex items-center gap-2 font-medium text-danger">
            <AlertTriangle className="size-3.5" aria-hidden /> These files have problems
          </p>
          <ul className="mt-1.5 list-disc space-y-0.5 pl-5">
            {upload.problems.map((p, i) => (
              <li key={i}>
                <strong>{p.file}</strong>
                {p.member ? ` (${p.member})` : ""}
                {p.line != null ? `, line ${p.line}` : ""}: {p.reason}
                {p.acceptable && p.code && (
                  <span className="mt-1.5 flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      disabled={busy || abandon.isPending}
                      onClick={() => void keepAsLinks(upload)}
                    >
                      Keep them as links and continue
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy || abandon.isPending}
                      onClick={() => discard(upload.id)}
                    >
                      Start over
                    </Button>
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      <FormError message={error ?? undefined} />

      {phase !== "done" && (
        <div className="flex flex-wrap gap-2">
          <Button onClick={begin} loading={start.isPending || phase === "sending"} disabled={busy}>
            <FileUp className="size-4" aria-hidden /> {resuming ? "Carry on" : "Upload"}
          </Button>
          {(upload || resuming) && (
            <Button
              variant="outline"
              disabled={phase === "checking"}
              loading={abandon.isPending}
              onClick={() => discard((upload ?? resuming)!.id)}
            >
              Start over
            </Button>
          )}
        </div>
      )}
      {upload && upload.warnings.length > 0 && (
        <ul className="space-y-1 text-xs text-muted-foreground">
          {upload.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
