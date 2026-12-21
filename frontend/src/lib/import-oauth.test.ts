import { describe, expect, it } from "vitest";

import { oauthResultMessage, parseOAuthFinish } from "./import-oauth";

describe("parseOAuthFinish", () => {
  it("reads source and connection from the query, the rest from the fragment", () => {
    expect(
      parseOAuthFinish(
        "?import_oauth=finish&source=zoho&connection=c1",
        "#state=s%2B1&code=abc&location=eu",
      ),
    ).toEqual({ source: "zoho", connection: "c1", state: "s+1", code: "abc", location: "eu" });
  });
  it("omits location and connection when absent", () => {
    expect(parseOAuthFinish("?import_oauth=finish&source=hubspot", "#state=s&code=c")).toEqual({
      source: "hubspot",
      connection: null,
      state: "s",
      code: "c",
    });
  });
  it("rejects other results, unknown sources and missing code/state", () => {
    expect(parseOAuthFinish("?import_oauth=denied&source=zoho", "")).toBeNull();
    expect(parseOAuthFinish("?import_oauth=finish&source=zendesk", "#state=s&code=c")).toBeNull();
    expect(parseOAuthFinish("?import_oauth=finish&source=zoho", "#state=s")).toBeNull();
  });
});

describe("oauthResultMessage", () => {
  it("explains wrong_member", () => {
    expect(oauthResultMessage("wrong_member", "Zoho")).toMatch(/started by someone else/);
  });
});
