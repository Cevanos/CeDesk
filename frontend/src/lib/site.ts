/** The public address of this site, for the help center's canonical URLs and sitemap. */
export function siteUrl(): string {
  const raw = process.env.SITE_URL?.trim().replace(/\/+$/, "");
  return raw && /^https?:\/\//.test(raw) ? raw : "http://localhost:3000";
}
