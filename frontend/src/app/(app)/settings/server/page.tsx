import type { Metadata } from "next";

import { ServerView } from "@/components/workspace/server-view";

export const metadata: Metadata = { title: "Server" };

export default function Page() {
  return <ServerView />;
}
