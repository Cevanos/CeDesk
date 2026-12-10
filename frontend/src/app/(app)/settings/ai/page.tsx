import type { Metadata } from "next";
import { Suspense } from "react";

import { AiSettingsView } from "@/components/ai/settings/ai-settings-view";

export const metadata: Metadata = { title: "AI" };

export default function Page() {
  return (
    <Suspense>
      <AiSettingsView />
    </Suspense>
  );
}
