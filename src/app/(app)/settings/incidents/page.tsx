import type { Metadata } from "next";

import { IncidentSettingsView } from "@/components/workspace/incident-settings-view";

export const metadata: Metadata = { title: "Incidents" };

export default function Page() {
  return <IncidentSettingsView />;
}
