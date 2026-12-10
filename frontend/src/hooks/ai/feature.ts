"use client";

import { useMe } from "@/hooks/use-auth";
import { aiBanner, canManageAi, featureState, featureUsable, featureVisible } from "@/lib/ai";
import type { AiFeatureKey, AiFeatureState } from "@/lib/api/ai-types";

/**
 * One AI feature's state from GET /me.
 * `visible`: draw it (hidden for `no_access` / `not_built`).
 * `usable`: it works now; otherwise draw it disabled and show `reason`.
 */
export function useAiFeature(key: AiFeatureKey): AiFeatureState & {
  visible: boolean;
  usable: boolean;
  loading: boolean;
} {
  const me = useMe();
  const s = featureState(me.data, key);
  return {
    ...s,
    visible: featureVisible(s),
    usable: featureUsable(s),
    loading: me.isPending,
  };
}

/** The workspace-level AI state and the banner text for it (null when nothing to say). */
export function useAiBanner() {
  const me = useMe();
  return { state: me.data?.ai_state, banner: aiBanner(me.data?.ai_state) };
}

export function useCanManageAi(): boolean {
  const me = useMe();
  return canManageAi(me.data);
}
