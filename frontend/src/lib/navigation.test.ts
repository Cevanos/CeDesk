import { afterEach, describe, expect, it, vi } from "vitest";

import { hardNavigate } from "./navigation";

describe("hardNavigate", () => {
  afterEach(() => vi.unstubAllGlobals());

  const go = (url: string) => {
    const location = { origin: "https://app.example", href: "" };
    vi.stubGlobal("window", { location });
    hardNavigate(url);
    return location.href;
  };

  it("goes to a path on this site", () => {
    expect(go("/tickets?a=1#b")).toBe("https://app.example/tickets?a=1#b");
  });
  it.each(["https://evil.example", "//evil.example", "/\t/evil.example", "javascript:alert(1)"])(
    "stays on the site for %j",
    (url) => expect(go(url)).toBe("/"),
  );
});
