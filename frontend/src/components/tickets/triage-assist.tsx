"use client";

import { BookOpen, CheckCircle2, Link2, Wand2 } from "lucide-react";
import { toast } from "sonner";

import { Badge, Button } from "@/components/ui/primitives";
import { useMe } from "@/hooks/use-auth";
import { useTicket } from "@/hooks/use-tickets";
import { useRunMacro } from "@/hooks/workspace/macros";
import { ApiError } from "@/lib/api/client";
import type { SuggestedArticle, SuggestedMacro, TriageAssist } from "@/lib/api/triage-types";
import { blockersText, macroTip, nextActionLabel, percent } from "@/lib/triage";

/** Public help-center address of an article (the page is `/{workspace}/help/{id}/{slug}`). */
export function articleHref(workspace: string | undefined, a: SuggestedArticle): string | null {
  if (!workspace) return null;
  return `/${encodeURIComponent(workspace)}/help/${encodeURIComponent(a.article_id)}/${encodeURIComponent(a.slug)}`;
}

/** True when there is anything at all to draw. Empty parts never get a heading. */
export function hasAssist(a: TriageAssist | undefined): a is TriageAssist {
  if (!a) return false;
  return Boolean(
    a.next_action ||
    a.macros?.length ||
    a.articles?.length ||
    a.ai_resolvable?.eligible ||
    a.ai_resolvable?.blockers?.length,
  );
}

/** Runs the existing macro route. A person always clicks: nothing here runs by itself. */
function useRunSuggestedMacro(ticketId: string) {
  const ticket = useTicket(ticketId);
  const run = useRunMacro(ticketId);
  const etag = ticket.data?.etag ?? null;
  const go = (macroId: string, name: string) =>
    run.mutate(
      { macroId, etag },
      {
        onSuccess: () => toast.success(`Ran “${name}”`),
        onError: (e) => {
          if (e instanceof ApiError && e.status === 409) {
            toast.error("The ticket changed. Try again.");
          } else if (!(e instanceof ApiError)) toast.error("Couldn't run the macro");
        },
      },
    );
  return { go, pending: run.isPending };
}

/** Asks the reply box to add text (the composer listens for this). */
export function insertIntoReply(text: string) {
  window.dispatchEvent(new CustomEvent("cedesk:insert", { detail: { text } }));
}

function MacroChip({
  m,
  canRun,
  run,
}: {
  m: SuggestedMacro;
  canRun: boolean;
  run: ReturnType<typeof useRunSuggestedMacro>;
}) {
  return (
    <li
      className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-2 py-1 text-sm"
      title={macroTip(m)}
    >
      <Wand2 className="size-3.5 text-muted-foreground" aria-hidden />
      <span className="font-medium">{m.name}</span>
      {canRun && (
        <Button
          size="sm"
          variant="outline"
          disabled={run.pending}
          aria-label={`Run ${m.name}`}
          onClick={() => run.go(m.macro_id, m.name)}
        >
          Run
        </Button>
      )}
    </li>
  );
}

/**
 * Phase 3 on the AI Triage card: the next best action, suggested macros and articles, and
 * whether AI could resolve the ticket. Every action is a person's click on a normal button.
 */
export function TriageAssistBlock({
  ticketId,
  assist,
  canRun,
  canReply,
  showAi,
}: {
  ticketId: string;
  assist: TriageAssist;
  canRun: boolean;
  canReply: boolean;
  /** False when the AI is locked: only the CeDesk-only (history) macros remain. */
  showAi: boolean;
}) {
  const run = useRunSuggestedMacro(ticketId);
  const workspace = useMe().data?.workspace;
  const next = showAi ? assist.next_action : null;
  const macros = showAi ? assist.macros : assist.macros.filter((m) => m.source === "history");
  const articles = showAi ? assist.articles : [];
  const resolvable = showAi ? assist.ai_resolvable : null;
  const blockers = resolvable && !resolvable.value ? blockersText(resolvable.blockers) : "";

  if (!next && !macros.length && !articles.length && !resolvable?.eligible && !blockers) {
    return null;
  }

  return (
    <div className="mt-3 space-y-2.5 border-t border-border pt-3" aria-label="Next steps">
      {(next || resolvable?.eligible || blockers) && (
        <div className="flex flex-wrap items-start gap-x-3 gap-y-1.5">
          {next && (
            <div className="min-w-0 flex-1 basis-56" title={next.reason ?? undefined}>
              <p className="text-sm font-medium">
                <span className="text-muted-foreground">Next: </span>
                {nextActionLabel(next.kind)}
                {typeof next.confidence === "number" && (
                  <Badge className="ml-2" title="How sure the AI is">
                    {percent(next.confidence)}
                  </Badge>
                )}
              </p>
              {next.steps?.length ? (
                <ol className="mt-1 list-decimal space-y-0.5 pl-5 text-xs text-muted-foreground">
                  {next.steps.slice(0, 3).map((s, i) => (
                    <li key={i}>{s}</li>
                  ))}
                </ol>
              ) : null}
              {next.kind === "apply_macro" && next.macro_id && canRun && (
                <Button
                  size="sm"
                  className="mt-1.5"
                  disabled={run.pending}
                  onClick={() => run.go(next.macro_id!, next.macro_name ?? "macro")}
                >
                  <Wand2 className="size-3.5" aria-hidden /> Run “{next.macro_name ?? "macro"}”
                </Button>
              )}
            </div>
          )}
          <div className="flex flex-col items-start gap-1">
            {resolvable?.eligible && (
              <Badge tone="success" title="The AI is sure it could handle this on its own">
                <CheckCircle2 className="mr-1 size-3" aria-hidden /> AI can resolve this
              </Badge>
            )}
            {blockers && <p className="text-xs text-muted-foreground">{blockers}</p>}
          </div>
        </div>
      )}

      {macros.length > 0 && (
        <div>
          <h3 className="mb-1 text-xs font-semibold text-muted-foreground">Suggested macros</h3>
          <ul className="flex flex-wrap gap-1.5">
            {macros.slice(0, 3).map((m) => (
              <MacroChip key={m.macro_id} m={m} canRun={canRun} run={run} />
            ))}
          </ul>
        </div>
      )}

      {articles.length > 0 && (
        <div>
          <h3 className="mb-1 text-xs font-semibold text-muted-foreground">Help articles</h3>
          <ul className="space-y-1">
            {articles.slice(0, 3).map((a) => {
              const href = articleHref(workspace, a);
              return (
                <li
                  key={a.article_id}
                  className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm"
                >
                  <BookOpen className="size-3.5 text-muted-foreground" aria-hidden />
                  <span className="min-w-0 flex-1 font-medium wrap-break-word">{a.title}</span>
                  {href && (
                    <a
                      href={href}
                      target="_blank"
                      rel="noreferrer"
                      className="text-xs font-medium text-primary-ink hover:underline"
                    >
                      Open
                    </a>
                  )}
                  {canReply && href && (
                    <button
                      type="button"
                      className="inline-flex items-center gap-1 text-xs font-medium text-primary-ink hover:underline"
                      onClick={() =>
                        insertIntoReply(`${a.title}: ${window.location.origin}${href}`)
                      }
                    >
                      <Link2 className="size-3" aria-hidden /> Insert link
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}
