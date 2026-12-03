"use client";

import { AiActivityView } from "@/components/ai/activity/activity-view";

/** The "AI" tab on the ticket page: the action log filtered to this ticket. */
export function TicketAiActions({ ticketId }: { ticketId: string }) {
  return <AiActivityView ticketId={ticketId} />;
}
