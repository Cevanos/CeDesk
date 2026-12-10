import type { Metadata } from "next";
import { Suspense } from "react";

import { AiPageView } from "@/components/ai/activity/ai-page-view";

export const metadata: Metadata = { title: "AI" };

export default function Page() {
  return (
    <Suspense>
      <AiPageView />
    </Suspense>
  );
}
