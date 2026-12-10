"use client";

import { Copy, Sparkles } from "lucide-react";
import { toast } from "sonner";

import { AiGate } from "@/components/ai/gate";
import { Badge, Button, Card, EmptyState, Skeleton } from "@/components/ui/primitives";
import { LoadError } from "@/components/workspace/list-shared";
import {
  useDismissGap,
  useDraftArticleFromGap,
  useEditSuggestion,
  useHelpGaps,
  useSearchMisses,
  useVoteReasons,
} from "@/hooks/ai/content";
import { aiError } from "@/lib/ai";

/** Gaps tab: what customers searched for and did not find (always works) and the AI's gap list. */
export function HelpGaps({ onOpenArticle }: { onOpenArticle: (id: string) => void }) {
  return (
    <div className="space-y-4">
      <SearchMisses />
      <AiGate feature="help_gaps">
        <GapList onOpenArticle={onOpenArticle} />
      </AiGate>
    </div>
  );
}

function SearchMisses() {
  const misses = useSearchMisses({});
  return (
    <Card className="p-4">
      <h2 className="text-sm font-semibold">Searches with no answer</h2>
      <p className="mb-3 text-xs text-muted-foreground">
        What customers typed into the help center and found nothing.
      </p>
      {misses.isPending ? (
        <Skeleton className="h-24" />
      ) : misses.isError ? (
        <LoadError error={misses.error} />
      ) : misses.data.length === 0 ? (
        <p className="text-sm text-muted-foreground">No missed searches yet.</p>
      ) : (
        <ul className="divide-y divide-border">
          {misses.data.map((m) => (
            <li key={m.query} className="flex items-center justify-between gap-3 py-2 text-sm">
              <span className="min-w-0 truncate">“{m.query}”</span>
              <Badge>{m.count}×</Badge>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function GapList({ onOpenArticle }: { onOpenArticle: (id: string) => void }) {
  const gaps = useHelpGaps("open");
  const draft = useDraftArticleFromGap();
  const dismiss = useDismissGap();

  return (
    <Card className="p-4">
      <h2 className="flex items-center gap-1.5 text-sm font-semibold">
        <Sparkles className="size-3.5" aria-hidden /> Topics missing from the help center
      </h2>
      <p className="mb-3 text-xs text-muted-foreground">
        Questions that keep coming up with no article. A draft is never published by itself.
      </p>
      {gaps.isPending ? (
        <Skeleton className="h-24" />
      ) : gaps.isError ? (
        <LoadError error={gaps.error} />
      ) : gaps.data.length === 0 ? (
        <EmptyState title="No gaps found">Nothing is missing right now.</EmptyState>
      ) : (
        <ul className="divide-y divide-border">
          {gaps.data.map((g) => (
            <li key={g.id} className="space-y-1.5 py-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{g.title ?? g.topic ?? "Untitled topic"}</span>
                {g.count != null && <Badge>{g.count} asked</Badge>}
                <div className="ml-auto flex gap-2">
                  {g.article_id ? (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => onOpenArticle(g.article_id!)}
                    >
                      Open draft
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      loading={draft.isPending && draft.variables === g.id}
                      onClick={() =>
                        draft.mutate(g.id, {
                          onSuccess: (r) => {
                            toast.success("Draft article created");
                            if (r?.id) onOpenArticle(r.id);
                          },
                          onError: (e) => toast.error(aiError(e)),
                        })
                      }
                    >
                      Draft article
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={dismiss.isPending}
                    onClick={() =>
                      dismiss.mutate(g.id, {
                        onSuccess: () => toast.success("Dismissed"),
                        onError: (e) => toast.error(aiError(e)),
                      })
                    }
                  >
                    Dismiss
                  </Button>
                </div>
              </div>
              {!!g.examples?.length && (
                <ul className="list-disc pl-5 text-xs text-muted-foreground">
                  {g.examples.slice(0, 3).map((x) => (
                    <li key={x}>{x}</li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

/** In the article editor: why people voted "not helpful", and the AI's suggested edit (never applied by itself). */
export function ArticleFeedbackPanel({
  articleId,
  onCopy,
}: {
  articleId: string;
  onCopy: (text: string) => void;
}) {
  const reasons = useVoteReasons(articleId);
  return (
    <div className="space-y-3 rounded-lg border border-border bg-surface-2/40 p-3 text-sm">
      <div>
        <p className="mb-1 text-[13px] font-medium">Why people said “not helpful”</p>
        {reasons.isPending ? (
          <Skeleton className="h-10" />
        ) : !reasons.data?.length ? (
          <p className="text-xs text-muted-foreground">No reasons given yet.</p>
        ) : (
          <ul className="list-disc space-y-0.5 pl-5 text-xs">
            {reasons.data.slice(0, 10).map((r, i) => (
              <li key={r.id ?? i}>{r.reason}</li>
            ))}
          </ul>
        )}
      </div>
      <AiGate feature="help_gaps" quiet>
        <EditSuggestion articleId={articleId} onCopy={onCopy} />
      </AiGate>
    </div>
  );
}

function EditSuggestion({
  articleId,
  onCopy,
}: {
  articleId: string;
  onCopy: (text: string) => void;
}) {
  const s = useEditSuggestion(articleId);
  const text = s.data?.text ?? s.data?.body;
  if (!s.data || !text) return null;
  return (
    <div>
      <p className="mb-1 flex items-center gap-1.5 text-[13px] font-medium">
        <Sparkles className="size-3.5" aria-hidden /> Suggested edit
      </p>
      {s.data.reason && <p className="mb-1 text-xs text-muted-foreground">{s.data.reason}</p>}
      <pre className="max-h-48 overflow-auto rounded-md bg-background p-2 text-xs whitespace-pre-wrap">
        {text}
      </pre>
      <Button
        size="sm"
        variant="outline"
        className="mt-2"
        onClick={() => {
          onCopy(text);
          toast.success("Copied into the editor. Review it, then save.");
        }}
      >
        <Copy className="size-3.5" /> Copy into editor
      </Button>
    </div>
  );
}
