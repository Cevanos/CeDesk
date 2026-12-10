"use client";

import { GraduationCap, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { AiDisabledNote, AiGate } from "@/components/ai/gate";
import { ErrorLine, ManageNote, ToggleRow } from "@/components/ai/settings/shared";
import { useConfirm } from "@/components/ui/confirm";
import { Button, Card, EmptyState, Skeleton } from "@/components/ui/primitives";
import { SectionHeader } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { useCanManageAi } from "@/hooks/ai/feature";
import {
  useAiSettings,
  useDeleteLearningExample,
  useLearningExamples,
  useSaveAiSettings,
} from "@/hooks/ai/settings";
import { aiError } from "@/lib/ai";
import { formatDateTime } from "@/lib/utils";

export function LearningTab() {
  return (
    <section aria-label="Learning">
      <SectionHeader
        icon={GraduationCap}
        title="Learning from edits"
        description="AI keeps the drafts your team edited and what was sent, and learns your style."
      />
      <AiGate feature="learning" fallback={(r) => <AiDisabledNote reason={r} />}>
        <LearningBody />
      </AiGate>
    </section>
  );
}

function LearningBody() {
  const manage = useCanManageAi();
  const settings = useAiSettings();
  const save = useSaveAiSettings();
  const enabled = settings.data?.learning_enabled === true;
  const examples = useLearningExamples(enabled);
  const del = useDeleteLearningExample();
  const { ask, dialog } = useConfirm();

  return (
    <div className="space-y-4">
      <ManageNote />
      <Card className="p-5">
        {settings.isPending ? (
          <Skeleton className="h-10" />
        ) : (
          <ToggleRow
            title="Learn from edits"
            hint="Off by default. Turning it on needs Cevanos. Examples stay in your workspace."
          >
            <Switch
              label="Learn from edits"
              checked={enabled}
              disabled={!manage || save.isPending}
              onChange={(v) =>
                save.mutate(
                  { learning_enabled: v },
                  {
                    onSuccess: () => toast.success(v ? "Learning is on" : "Learning is off"),
                    onError: (e) => toast.error(aiError(e)),
                  },
                )
              }
            />
          </ToggleRow>
        )}
        <div className="mt-2">
          <ErrorLine error={save.error} />
        </div>
      </Card>

      {enabled && (
        <Card className="divide-y divide-border">
          {examples.isPending ? (
            <Skeleton className="m-4 h-24" />
          ) : examples.isError ? (
            <p className="p-4 text-sm text-danger">{aiError(examples.error)}</p>
          ) : examples.data.length === 0 ? (
            <EmptyState title="No examples kept yet">
              Edited drafts will show up here after agents send them.
            </EmptyState>
          ) : (
            examples.data.map((x) => (
              <div key={x.id} className="flex items-start gap-3 p-4">
                <div className="grid min-w-0 flex-1 gap-3 sm:grid-cols-2">
                  <div>
                    <p className="text-xs font-medium text-muted-foreground">AI draft</p>
                    <p className="mt-1 text-sm whitespace-pre-wrap">{x.draft}</p>
                  </div>
                  <div>
                    <p className="text-xs font-medium text-muted-foreground">Sent</p>
                    <p className="mt-1 text-sm whitespace-pre-wrap">{x.sent}</p>
                  </div>
                  {x.created_at && (
                    <p className="text-xs text-muted-foreground sm:col-span-2">
                      {formatDateTime(x.created_at)}
                    </p>
                  )}
                </div>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="Delete example"
                  disabled={!manage}
                  onClick={() =>
                    ask({
                      title: "Delete this example?",
                      message: "The AI will no longer learn from it.",
                      confirmLabel: "Delete",
                      run: () =>
                        del.mutateAsync(x.id).then(
                          () => toast.success("Example deleted"),
                          (e) => toast.error(aiError(e)),
                        ),
                    })
                  }
                >
                  <Trash2 className="size-4" aria-hidden />
                </Button>
              </div>
            ))
          )}
        </Card>
      )}
      {dialog}
    </div>
  );
}
