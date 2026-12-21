import { describe, expect, it } from "vitest";

import { ALLOWED_AREAS, isPortalPath, isPublicPath, isRateLimitedPath } from "@/lib/server/config";

describe("proxy path classes", () => {
  it("treats the public area and portal sign-in as token-free", () => {
    expect(isPublicPath("auth/sign-in")).toBe(true);
    expect(isPublicPath("public/csat/tok")).toBe(true);
    expect(isPublicPath("public/acme/articles/a1/vote")).toBe(true);
    expect(isPublicPath("portal/acme/code")).toBe(true);
    expect(isPublicPath("portal/acme/session")).toBe(true);
  });

  it("opens the four sign-up calls without a session and rate limits all but the config", () => {
    for (const p of [
      "auth/signup-config",
      "auth/signup",
      "auth/signup/verify",
      "auth/signup/resend",
    ])
      expect(isPublicPath(p)).toBe(true);
    for (const p of ["auth/signup", "auth/signup/verify", "auth/signup/resend"])
      expect(isRateLimitedPath(p)).toBe(true);
    expect(isRateLimitedPath("auth/signup-config")).toBe(false);
    expect(isPublicPath("auth/signup/other")).toBe(false);
  });

  it("keeps every other portal and agent route behind a token", () => {
    expect(isPublicPath("portal/tickets")).toBe(false);
    expect(isPublicPath("portal/sign-out")).toBe(false);
    expect(isPublicPath("portal/acme/other")).toBe(false);
    expect(isPublicPath("tickets")).toBe(false);
    expect(isPublicPath("publicity/x")).toBe(false);
  });

  it("knows the portal area", () => {
    expect(isPortalPath("portal/tickets/1")).toBe(true);
    expect(isPortalPath("portals")).toBe(false);
    expect(isPortalPath("tickets/portal/1")).toBe(false);
  });

  it("rate limits credential calls including the portal code and session", () => {
    expect(isRateLimitedPath("auth/sign-in")).toBe(true);
    expect(isRateLimitedPath("portal/acme/code")).toBe(true);
    expect(isRateLimitedPath("portal/acme/session")).toBe(true);
    expect(isRateLimitedPath("portal/tickets")).toBe(false);
  });

  it("allows the Phase 2 areas", () => {
    for (const a of ["portal", "public", "reports", "holidays", "articles", "triage-settings"])
      expect(ALLOWED_AREAS.has(a)).toBe(true);
  });

  it("allows the AI Triage intents area", () => {
    expect(ALLOWED_AREAS.has("triage")).toBe(true);
  });

  it("allows the Phase 3 reporting areas", () => {
    for (const a of ["reports", "dashboards", "report-schedules"])
      expect(ALLOWED_AREAS.has(a)).toBe(true);
  });

  it("allows the Phase 5 automation areas", () => {
    for (const a of ["rules", "flows", "automation"]) expect(ALLOWED_AREAS.has(a)).toBe(true);
  });

  it("allows the Phase 2 contacts areas", () => {
    for (const a of ["contacts", "contact-fields", "segments", "companies"])
      expect(ALLOWED_AREAS.has(a)).toBe(true);
  });

  it("allows the AI-native areas", () => {
    for (const a of ["ai", "briefing", "ask", "messages", "assist"]) {
      expect(ALLOWED_AREAS.has(a)).toBe(true);
    }
  });

  it("allows the inbox-tool areas (saved views and auto-close)", () => {
    for (const a of ["views", "auto-close"]) expect(ALLOWED_AREAS.has(a)).toBe(true);
  });

  it("allows the Phase 3 admin and developer areas the Settings screens call", () => {
    for (const a of [
      "roles",
      "apps",
      "api-keys",
      "webhooks",
      "audit",
      "privacy",
      "retention",
      "usage",
      "security",
      "security-settings",
      "sso-settings",
      "demo",
      "time",
      "side-conversations",
    ])
      expect(ALLOWED_AREAS.has(a)).toBe(true);
  });

  it("allows the Phase 6 campaign areas", () => {
    for (const a of ["campaigns", "suppressions", "public"])
      expect(ALLOWED_AREAS.has(a)).toBe(true);
  });

  it("allows the differentiator areas (receipts, replays, proposals, incidents, ops)", () => {
    for (const a of [
      "resolution-receipts",
      "replays",
      "proposals",
      "incidents",
      "incident-settings",
      "ops",
    ])
      expect(ALLOWED_AREAS.has(a)).toBe(true);
  });

  it("keeps the outside-agent API out of the browser proxy", () => {
    expect(ALLOWED_AREAS.has("agent")).toBe(false);
  });

  it("still refuses an area the app does not use", () => {
    expect(ALLOWED_AREAS.has("internal")).toBe(false);
    expect(ALLOWED_AREAS.has("admin")).toBe(false);
  });
});
