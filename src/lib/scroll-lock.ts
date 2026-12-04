let locks = 0;
let saved = "";

/**
 * Lock page scroll while an overlay is open. Ref-counted, so stacked or overlapping overlays
 * (and effect re-runs) can never restore a stale "hidden" and leave the page unscrollable.
 * Returns the release function.
 */
export function lockScroll(): () => void {
  if (typeof document === "undefined") return () => {};
  if (locks++ === 0) {
    saved = document.body.style.overflow;
    document.body.style.overflow = "hidden";
  }
  let released = false;
  return () => {
    if (released) return;
    released = true;
    if (--locks === 0) document.body.style.overflow = saved;
  };
}
