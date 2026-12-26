import type { MetadataRoute } from "next";

/**
 * Nothing on this deployment belongs in search results: every response carries
 * `X-Robots-Tag: noindex` (next.config.ts). Crawling stays allowed on purpose, so search
 * engines can read that header and drop pages they indexed earlier.
 */
export default function robots(): MetadataRoute.Robots {
  return { rules: { userAgent: "*", allow: "/" } };
}
