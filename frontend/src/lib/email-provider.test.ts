import { describe, expect, it } from "vitest";

import { buildBody, initialDraft } from "@/components/workspace/provider-dialog";
import { generatePassword, maskedHint, postmarkUrl, sortCatalog } from "@/lib/email-provider";

describe("email provider helpers", () => {
  it("builds the Postmark address with the password", () => {
    expect(postmarkUrl("https://app.example.com/inbound/providers/postmark/abc", "secret123")).toBe(
      "https://postmark:secret123@app.example.com/inbound/providers/postmark/abc",
    );
    expect(postmarkUrl(null, "x")).toBeNull();
    expect(postmarkUrl("https://a.b/c", "")).toBeNull();
  });

  it("generates a 24 character password without a colon", () => {
    const p = generatePassword();
    expect(p).toHaveLength(24);
    expect(p).not.toContain(":");
  });

  it("masks a secret hint", () => {
    expect(maskedHint("wxyzabcd")).toBe("••••abcd");
    expect(maskedHint(null)).toBe("");
  });

  it("orders the kinds as the screen asks", () => {
    const kinds = ["smtp", "postmark", "ses", "mailgun", "zoho", "sendgrid"].map((kind) => ({
      kind,
      label: kind,
    }));
    expect(sortCatalog(kinds).map((c) => c.kind)).toEqual([
      "ses",
      "zoho",
      "sendgrid",
      "mailgun",
      "postmark",
      "smtp",
    ]);
  });

  it("sends only what changed on edit, and never the read-only external id", () => {
    const existing = {
      id: "1",
      kind: "smtp",
      name: "Mail",
      enabled: true,
      is_default: false,
      status: "active",
      config: {
        host: "smtp.a.com",
        port: 587,
        security: "starttls",
        username: "u",
        external_id: "e",
      },
      inbound_mode: "none",
      inbound_config: {},
    };
    const d = initialDraft("smtp", undefined, existing);
    expect(buildBody("smtp", d, existing)).toEqual({});
    const body = buildBody(
      "smtp",
      { ...d, config: { ...d.config, port: "465" }, secret: "pw" },
      existing,
    );
    expect(body.config).toEqual({
      host: "smtp.a.com",
      port: 465,
      security: "starttls",
      username: "u",
    });
    expect(body.secret).toBe("pw");
    expect(body.name).toBeUndefined();
  });
});
