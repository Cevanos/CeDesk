"use client";

import { Sparkles } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { AiActivityView } from "@/components/ai/activity/activity-view";
import { HandoverInsightsView } from "@/components/ai/activity/handover-insights-view";
import { AiBadge } from "@/components/ui/ai";
import { PageContainer, PageHeader } from "@/components/ui/page-header";
import { useAiFeature, useCanManageAi } from "@/hooks/ai/feature";
import { cn } from "@/lib/utils";

type Tab = "activity" | "handover";

export function AiPageView() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const canManage = useCanManageAi();
  const handover = useAiFeature("handover_insights");
  const showHandover = canManage && handover.visible;
  const lockedReason = handover.usable ? null : (handover.reason ?? "Available with Cevanos.");

  const wanted = params.get("tab") === "handover" ? "handover" : "activity";
  const tab: Tab =
    wanted === "handover" && showHandover && handover.usable ? "handover" : "activity";

  const select = (t: Tab) => {
    const next = new URLSearchParams(params.toString());
    if (t === "activity") next.delete("tab");
    else next.set("tab", "handover");
    const q = next.toString();
    router.replace(q ? `${pathname}?${q}` : pathname, { scroll: false });
  };

  const tabs: { id: Tab; label: string; disabled?: boolean; title?: string }[] = [
    { id: "activity", label: "Activity" },
    ...(showHandover
      ? [
          {
            id: "handover" as const,
            label: "Handover insights",
            disabled: !handover.usable,
            title: lockedReason ?? undefined,
          },
        ]
      : []),
  ];

  return (
    <PageContainer>
      <PageHeader
        icon={Sparkles}
        title="AI"
        badge={<AiBadge />}
        description="What the AI did, what it suggests, and what you can undo."
      />
      <div role="tablist" aria-label="AI" className="mt-5 flex gap-1 border-b border-border">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            id={`ai-tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`ai-panel-${t.id}`}
            disabled={t.disabled}
            title={t.title}
            onClick={() => select(t.id)}
            className={cn(
              "-mb-px border-b-2 px-4 py-2.5 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
              tab === t.id
                ? "border-primary text-foreground"
                : "border-transparent text-muted-foreground enabled:hover:text-foreground",
            )}
          >
            {t.label}
          </button>
        ))}
      </div>
      {lockedReason && showHandover && (
        <p className="mt-2 text-xs text-muted-foreground">Handover insights: {lockedReason}</p>
      )}
      <div
        role="tabpanel"
        id={`ai-panel-${tab}`}
        aria-labelledby={`ai-tab-${tab}`}
        className="mt-5"
      >
        {tab === "activity" ? <AiActivityView /> : <HandoverInsightsView />}
      </div>
    </PageContainer>
  );
}
