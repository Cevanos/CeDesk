import type { Metadata } from "next";

import { CompaniesSettings } from "@/components/companies/companies-backfill";

export const metadata: Metadata = { title: "Companies settings" };

export default function Page() {
  return <CompaniesSettings />;
}
