/** Companies: a group of contacts (one company per contact). */

import type { ContactRow } from "@/lib/api/contacts-types";
import type { TicketSummary } from "@/lib/api/types";

export interface Company {
  id: string;
  name: string;
  /** Leaves out erased contacts. */
  member_count: number;
  created_at: string;
  updated_at: string;
}

/** `GET /companies/{id}`: the ticket counts only cover tickets the signed-in agent may see. */
export interface CompanyDetail extends Company {
  open_tickets: number;
  total_tickets: number;
}

export interface CompanyTickets {
  company: Company;
  tickets: TicketSummary[];
  next_cursor: string | null;
}

export interface CompanyMembersPage {
  members: ContactRow[];
  next_cursor: string | null;
}

export interface CompanyBackfillResult {
  created: number;
  linked: number;
  remaining: number;
  skipped_over_cap: number;
}

export const COMPANY_NAME_MAX = 200;
export const COMPANY_MEMBERS_MAX = 100;
