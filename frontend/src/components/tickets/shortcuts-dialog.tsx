"use client";

import { Keyboard } from "lucide-react";

import { Dialog } from "@/components/ui/overlay";
import { SHORTCUTS } from "@/hooks/use-ticket-shortcuts";

export function ShortcutsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onClose={onClose} title="Keyboard shortcuts">
      <ul className="space-y-1.5">
        {SHORTCUTS.map((s) => (
          <li key={s.key} className="flex items-center gap-3 text-sm">
            <kbd className="grid h-7 min-w-7 place-items-center rounded-md border border-border bg-surface-2 px-2 font-mono text-xs font-semibold">
              {s.key}
            </kbd>
            <span>{s.label}</span>
          </li>
        ))}
      </ul>
      <p className="mt-4 flex items-center gap-1.5 text-xs text-muted-foreground">
        <Keyboard className="size-3.5" aria-hidden /> Shortcuts are off while you type in a box.
      </p>
    </Dialog>
  );
}
