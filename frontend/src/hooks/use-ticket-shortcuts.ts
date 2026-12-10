"use client";

import { useEffect, useRef } from "react";

/** True while the person is typing, so a letter key is text and not a shortcut. */
export function isTypingTarget(t: EventTarget | null): boolean {
  if (!(t instanceof HTMLElement)) return false;
  const tag = t.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || t.isContentEditable;
}

export type ShortcutKey = "j" | "k" | "r" | "n" | "a" | "e" | "/" | "?";

export const SHORTCUTS: { key: ShortcutKey; label: string }[] = [
  { key: "j", label: "Next ticket in the queue" },
  { key: "k", label: "Previous ticket in the queue" },
  { key: "r", label: "Reply" },
  { key: "n", label: "Internal note" },
  { key: "a", label: "Assign to me" },
  { key: "e", label: "Resolve" },
  { key: "/", label: "Search" },
  { key: "?", label: "Show all shortcuts" },
];

/**
 * Single-key shortcuts for the ticket screen. Keys are never taken while typing in an input,
 * textarea or select, nor with Ctrl, Cmd or Alt held, and nothing happens while a dialog is open.
 */
export function useTicketShortcuts(handlers: Partial<Record<ShortcutKey, () => void>>) {
  // Always call the latest handlers without re-binding the listener on every render.
  const ref = useRef(handlers);
  useEffect(() => {
    ref.current = handlers;
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
      if (isTypingTarget(e.target)) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      const fn = ref.current[e.key as ShortcutKey];
      if (!fn) return;
      e.preventDefault();
      fn();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
