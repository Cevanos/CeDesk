import { Building2 } from "lucide-react";
import Link from "next/link";

import type { TicketCompany } from "@/lib/api/types";

/**
 * The customer's company on the ticket sidebar. The ticket counts are the ones this agent may
 * see (the server scopes them), so they are shown as given and never worked out here.
 */
export function TicketCompanyPanel({ company }: { company: TicketCompany | null | undefined }) {
  if (!company) return null;
  return (
    <div className="mt-3 flex items-start gap-3 border-t border-border pt-3 text-sm">
      <span
        aria-hidden
        className="grid size-8 flex-none place-items-center rounded-lg bg-primary-soft text-primary-ink"
      >
        <Building2 className="size-4" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-[11px] font-medium tracking-wider text-subtle-foreground uppercase">
          Company
        </p>
        <Link
          href={`/companies/${encodeURIComponent(company.id)}`}
          className="block truncate font-semibold text-primary-ink hover:underline"
        >
          {company.name}
        </Link>
        {company.member_count !== undefined && (
          <p className="text-xs text-muted-foreground">
            {company.member_count} {company.member_count === 1 ? "member" : "members"}
          </p>
        )}
        {company.open_tickets !== undefined && company.total_tickets !== undefined && (
          <p className="text-xs text-muted-foreground">
            {company.open_tickets} open / {company.total_tickets} total tickets
          </p>
        )}
      </div>
    </div>
  );
}
