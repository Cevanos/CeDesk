"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";

import { AutonomyTab } from "@/components/ai/settings/autonomy-tab";
import { GuardrailsTab } from "@/components/ai/settings/guardrails-tab";
import { LearningTab } from "@/components/ai/settings/learning-tab";
import { OverviewTab } from "@/components/ai/settings/overview-tab";
import { TriageTab } from "@/components/ai/settings/triage-tab";
import { UsageTab } from "@/components/ai/settings/usage-tab";
import { useAiFeature } from "@/hooks/ai/feature";
import { cn } from "@/lib/utils";

export const AI_TABS = [
  { id: "overview", label: "Overview" },
  { id: "usage", label: "Usage & limits" },
  { id: "guardrails", label: "Guardrails" },
  { id: "autonomy", label: "Autonomy" },
  { id: "learning", label: "Learning" },
  { id: "triage", label: "Triage" },
] as const;
export type AiTabId = (typeof AI_TABS)[number]["id"];

export const parseTab = (raw: string | null): AiTabId =>
  AI_TABS.find((t) => t.id === raw)?.id ?? "overview";

export function AiSettingsView() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const triage = useAiFeature("triage");
  // Triage is drawn unless the server hides it (no access, or not built yet).
  const tabs = AI_TABS.filter((t) => t.id !== "triage" || triage.visible);
  const tab = parseTab(params.get("tab"));

  const select = useCallback(
    (id: AiTabId) => {
      const next = new URLSearchParams(params.toString());
      if (id === "overview") next.delete("tab");
      else next.set("tab", id);
      const qs = next.toString();
      router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
    },
    [params, pathname, router],
  );

  return (
    <div className="space-y-5">
      <div
        role="tablist"
        aria-label="AI settings"
        className="flex max-w-full [scrollbar-width:none] overflow-x-auto rounded-xl border border-border bg-surface-2 p-1 sm:inline-flex [&::-webkit-scrollbar]:hidden"
      >
        {tabs.map((t) => (
          <button
            key={t.id}
            id={`ai-tab-${t.id}`}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            aria-controls="ai-tabpanel"
            onClick={() => select(t.id)}
            className={cn(
              "rounded-lg px-3.5 py-1.5 text-sm font-medium whitespace-nowrap transition-colors",
              tab === t.id
                ? "bg-surface text-foreground shadow-card"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div id="ai-tabpanel" role="tabpanel" aria-labelledby={`ai-tab-${tab}`}>
        {tab === "overview" && <OverviewTab />}
        {tab === "usage" && <UsageTab />}
        {tab === "guardrails" && <GuardrailsTab />}
        {tab === "autonomy" && <AutonomyTab />}
        {tab === "learning" && <LearningTab />}
        {tab === "triage" && <TriageTab />}
      </div>
    </div>
  );
}
