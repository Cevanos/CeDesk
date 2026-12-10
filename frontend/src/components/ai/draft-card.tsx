"use client";

import { Link2, Loader2, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { AiDisabledNote } from "@/components/ai/gate";
import { AiBadge } from "@/components/ui/ai";
import { Dialog } from "@/components/ui/overlay";
import { Badge, Button, Textarea } from "@/components/ui/primitives";
import { useAiFeature } from "@/hooks/ai/feature";
import { useAiDraft, useRefreshDraft, useRejectDraft } from "@/hooks/ai/work";
import { aiError } from "@/lib/ai";
import type { AiDraft, DraftRejectReason } from "@/lib/api/ai-types";

export const REJECT_REASONS: { value: DraftRejectReason; label: string }[] = [
  { value: "wrong_facts", label: "Wrong facts" },
  { value: "tone", label: "Wrong tone" },
  { value: "not_needed", label: "Not needed" },
  { value: "other", label: "Other" },
];

const BAND_TONE = { high: "success", medium: "warning", low: "neutral" } as const;

function RejectDialog({
  ticketId,
  draftId,
  onClose,
}: {
  ticketId: string;
  draftId: string;
  onClose: () => void;
}) {
  const reject = useRejectDraft(ticketId);
  const [reason, setReason] = useState<DraftRejectReason>("not_needed");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  return (
    <Dialog
      open
      onClose={onClose}
      title="Reject this draft"
      description="Tell the AI what was off."
    >
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          setError(null);
          reject.mutate(
            { draftId, reason, note: note.trim() || undefined },
            { onSuccess: onClose, onError: (err) => setError(aiError(err)) },
          );
        }}
      >
        <fieldset className="space-y-1.5">
          <legend className="sr-only">Reason</legend>
          {REJECT_REASONS.map((r) => (
            <label key={r.value} className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="reject-reason"
                value={r.value}
                checked={reason === r.value}
                onChange={() => setReason(r.value)}
                className="accent-[var(--primary)]"
              />
              {r.label}
            </label>
          ))}
        </fieldset>
        <Textarea
          aria-label="Note (optional)"
          placeholder="Note (optional)"
          rows={3}
          maxLength={1000}
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
        {error && (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={reject.isPending}>
            Reject
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/**
 * The reply the AI prepared in advance (feature `drafts_ahead`), above the reply box.
 * Use and Edit both hand the body to the reply box with the draft id; the box sends
 * `ai_draft_id`. `sentIds` are drafts already sent: they can't be used again (409).
 */
export function AiDraftCard({
  ticketId,
  onUse,
  sentIds,
}: {
  ticketId: string;
  onUse: (draft: AiDraft, mode: "use" | "edit") => void;
  sentIds?: ReadonlySet<string>;
}) {
  const f = useAiFeature("drafts_ahead");
  const q = useAiDraft(ticketId, f.visible);
  const refresh = useRefreshDraft(ticketId);
  const [rejecting, setRejecting] = useState(false);
  const [preparingFor, setPreparingFor] = useState<string | null | undefined>(undefined);

  const draft = q.data?.draft ?? null;
  const draftId = draft?.id ?? null;
  // "Preparing…" lasts until a different draft shows up (or 30 s pass).
  const preparing = preparingFor !== undefined && preparingFor === draftId;
  useEffect(() => {
    if (preparingFor === undefined) return;
    const t = setTimeout(() => setPreparingFor(undefined), 30_000);
    return () => clearTimeout(t);
  }, [preparingFor]);

  if (f.loading || !f.visible) return null;
  if (!f.usable && !draft) return <AiDisabledNote reason={f.reason} className="mb-1.5" />;

  const startRefresh = () =>
    refresh.mutate(undefined, {
      onSuccess: () => setPreparingFor(draftId),
      onError: (e) => toast.error(aiError(e)),
    });
  const refreshButton = f.usable && (
    <Button
      size="sm"
      variant="ghost"
      onClick={startRefresh}
      disabled={refresh.isPending || preparing}
    >
      {refresh.isPending || preparing ? (
        <>
          <Loader2 className="size-3.5 animate-spin" aria-hidden /> Preparing…
        </>
      ) : (
        <>
          <RefreshCw className="size-3.5" aria-hidden /> Refresh
        </>
      )}
    </Button>
  );

  if (!draft) {
    return f.usable ? <div className="px-1 pb-1.5">{refreshButton}</div> : null;
  }

  const sent = sentIds?.has(draft.id) ?? false;
  const band = (draft.confidence_band ?? "").toString().toLowerCase();
  const sources = (draft.sources ?? []).filter((s) => s.title || s.url);

  return (
    <section
      aria-label="AI draft reply"
      data-testid="ai-draft-card"
      className="ai-frame mx-1 mb-1.5 rounded-xl p-3"
    >
      {!f.usable && <AiDisabledNote reason={f.reason} className="mb-2" />}
      <div className="mb-1.5 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
        <AiBadge>AI draft</AiBadge>
        {band && (
          <Badge tone={BAND_TONE[band as keyof typeof BAND_TONE] ?? "neutral"}>
            {band} confidence
          </Badge>
        )}
        {!!draft.examples_used && (
          <span>
            learned from {draft.examples_used} past {draft.examples_used === 1 ? "edit" : "edits"}
          </span>
        )}
      </div>
      <p className="max-h-40 overflow-y-auto text-sm leading-relaxed wrap-break-word whitespace-pre-wrap">
        {draft.body}
      </p>
      {sources.length > 0 && (
        <ul className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px]" aria-label="Sources">
          {sources.map((s, i) => (
            <li key={s.url ?? s.article_id ?? i}>
              {s.url ? (
                <a
                  href={s.url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-primary-ink hover:underline"
                >
                  <Link2 className="size-3" aria-hidden /> {s.title ?? s.url}
                </a>
              ) : (
                <span className="text-muted-foreground">{s.title}</span>
              )}
            </li>
          ))}
        </ul>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <Button size="sm" disabled={sent} onClick={() => onUse(draft, "use")}>
          Use
        </Button>
        <Button size="sm" variant="outline" disabled={sent} onClick={() => onUse(draft, "edit")}>
          Edit
        </Button>
        <Button size="sm" variant="ghost" disabled={sent} onClick={() => setRejecting(true)}>
          Reject
        </Button>
        {refreshButton}
      </div>
      <p className="mt-1.5 text-[11px] text-subtle-foreground">
        {sent
          ? "This draft was already sent."
          : "Sent unchanged, the reply is labelled Sent by AI. If you edit it, it counts as yours."}
      </p>
      {rejecting && (
        <RejectDialog ticketId={ticketId} draftId={draft.id} onClose={() => setRejecting(false)} />
      )}
    </section>
  );
}
