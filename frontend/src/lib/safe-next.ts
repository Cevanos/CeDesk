/** Only same-origin relative paths are valid post-login redirects. */
export function safeNext(next?: string | null, fallback = "/tickets") {
  // A plain path on this site, without control characters.
  if (!next || !next.startsWith("/") || next.startsWith("//") || /[\\\p{Cc}]/u.test(next)) {
    return fallback;
  }
  return next;
}
