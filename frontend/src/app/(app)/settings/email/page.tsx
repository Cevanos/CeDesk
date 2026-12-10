import type { Metadata } from "next";
import { Suspense } from "react";

import { EmailView } from "@/components/workspace/email-view";

export const metadata: Metadata = { title: "Email" };

export default function Page() {
  return (
    <Suspense>
      <EmailView />
    </Suspense>
  );
}
