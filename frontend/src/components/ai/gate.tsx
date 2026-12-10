"use client";

import { Lock } from "lucide-react";
import type * as React from "react";

import { AiBadge } from "@/components/ui/ai";
import { useAiFeature } from "@/hooks/ai/feature";
import type { AiFeatureKey } from "@/lib/api/ai-types";
import { cn } from "@/lib/utils";

/**
 * Show, lock or hide an AI feature from GET /me (guide 0.1):
 * available → children; locked/off/paused → the `fallback` (default: a disabled note with the
 * reason, never hidden); no_access / not_built → nothing.
 */
export function AiGate({
  feature,
  children,
  fallback,
  quiet = false,
}: {
  feature: AiFeatureKey;
  children: React.ReactNode;
  /** What to draw when the feature is visible but not usable. Receives the reason. */
  fallback?: (reason: string | null | undefined) => React.ReactNode;
  /** Draw nothing at all when not usable (for small inline controls). */
  quiet?: boolean;
}) {
  const f = useAiFeature(feature);
  if (f.loading || !f.visible) return null;
  if (f.usable) return <>{children}</>;
  if (quiet) return null;
  return <>{fallback ? fallback(f.reason) : <AiDisabledNote reason={f.reason} />}</>;
}

/** The disabled look for a locked / off / paused feature, with its reason. */
export function AiDisabledNote({
  reason,
  className,
}: {
  reason?: string | null;
  className?: string;
}) {
  return (
    <div
      role="note"
      className={cn(
        "flex items-start gap-2 rounded-lg border border-dashed border-border bg-surface-2/60 px-3 py-2 text-xs text-muted-foreground",
        className,
      )}
    >
      <Lock className="mt-0.5 size-3.5 shrink-0" aria-hidden />
      <span>{reason || "This AI feature isn't available right now."}</span>
      <AiBadge className="ml-auto">AI</AiBadge>
    </div>
  );
}
