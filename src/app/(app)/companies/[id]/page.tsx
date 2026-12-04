import type { Metadata } from "next";

import { CompanyView } from "@/components/companies/company-view";

export const metadata: Metadata = { title: "Company" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <CompanyView id={id} />;
}
