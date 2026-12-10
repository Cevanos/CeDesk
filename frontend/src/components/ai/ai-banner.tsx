"use client";

import { Sparkles } from "lucide-react";
import Link from "next/link";

import { useAiBanner, useCanManageAi } from "@/hooks/ai/feature";
import { cn } from "@/lib/utils";

const TONE = {
  danger: "bg-danger-soft text-danger",
  warning: "bg-warning-soft text-warning",
  info: "bg-surface-2 text-muted-foreground",
} as const;

/** One line under the top of the app when the workspace's AI is not `ok`. */
export function AiStateBanner() {
  const { banner } = useAiBanner();
  const admin = useCanManageAi();
  if (!banner) return null;
  return (
    <div
      role="status"
      className={cn(
        "flex items-center justify-center gap-2 px-4 py-2 text-center text-[13px] font-medium",
        TONE[banner.tone],
      )}
    >
      <Sparkles className="size-4 flex-none" aria-hidden />
      <span>{banner.text}</span>
      {admin && (
        <Link href="/settings/ai" className="underline underline-offset-2">
          AI settings
        </Link>
      )}
    </div>
  );
}
