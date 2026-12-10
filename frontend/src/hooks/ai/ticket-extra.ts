"use client";

import { useUpdateTicket } from "@/hooks/use-tickets";

/** Set the reply language of a ticket: `PATCH /tickets/{id} { language }`. */
export function useReplyLanguage(ticketId: string, etag: string | null) {
  const update = useUpdateTicket(ticketId);
  return {
    isPending: update.isPending,
    set: (language: string | null, opts?: { onError?: () => void }) =>
      update.mutate({ patch: { language }, etag }, { onError: opts?.onError }),
  };
}
