/** Full page load, for when a client-side transition would keep stale caches (e.g. sign-out). */
export function hardNavigate(url: string) {
  const target = new URL(url, window.location.origin);
  // Stays within this site.
  window.location.href = target.origin === window.location.origin ? target.href : "/";
}
