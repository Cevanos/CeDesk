"use client";

import { useWindowVirtualizer } from "@tanstack/react-virtual";
import { useState } from "react";

import { TicketRow } from "@/components/tickets/list/ticket-row";
import type { TriageIntent } from "@/lib/api/triage-types";
import type { TicketStatus, TicketSummary } from "@/lib/api/types";

/**
 * Window-scrolled virtual list: only the rows near the viewport are in the DOM,
 * so a queue that has been paged to hundreds of tickets stays fast. Row heights
 * vary (wrapping subjects, tags), so each row is measured after it renders.
 */
export function VirtualTicketList({
  rows,
  activeStatus,
  selectable = false,
  selected,
  onToggle,
  triage,
}: {
  rows: TicketSummary[];
  /** The tab's status; null when the tab spans statuses (every row shows its own). */
  activeStatus: TicketStatus | null;
  selectable?: boolean;
  selected?: ReadonlySet<string>;
  onToggle?: (id: string) => void;
  /** Present only when AI Triage is available: rows show its chips. */
  triage?: { intents: TriageIntent[] };
}) {
  const [list, setList] = useState<HTMLUListElement | null>(null);
  // Distance from the top of the document to the list, so window scroll offsets line up.
  const scrollMargin = list ? list.getBoundingClientRect().top + window.scrollY : 0;

  const virtualizer = useWindowVirtualizer({
    count: rows.length,
    estimateSize: () => 112,
    overscan: 8,
    scrollMargin,
    getItemKey: (i) => rows[i]?.id ?? i,
    initialRect: { width: 1024, height: 800 },
  });

  return (
    <ul ref={setList} className="relative" style={{ height: virtualizer.getTotalSize() }}>
      {virtualizer.getVirtualItems().map((v) => {
        const t = rows[v.index];
        if (!t) return null;
        return (
          <li
            key={v.key}
            data-index={v.index}
            ref={virtualizer.measureElement}
            className="absolute top-0 left-0 w-full border-b border-border"
            style={{ transform: `translateY(${v.start - virtualizer.options.scrollMargin}px)` }}
          >
            <TicketRow
              t={t}
              showStatus={activeStatus !== t.status}
              selectable={selectable}
              selected={selected?.has(t.id) ?? false}
              onToggle={() => onToggle?.(t.id)}
              triage={triage}
            />
          </li>
        );
      })}
    </ul>
  );
}
