import { describe, expect, it, vi } from "vitest";

import { strip } from "./docs";

vi.mock("server-only", () => ({}));

describe("strip", () => {
  it("removes tags, closed or not", () => {
    expect(strip("<b>Hi</b>  there <script")).toBe("Hi there");
  });
  it("decodes each entity once", () => {
    expect(strip("&amp;lt;b&gt; isn&#x27;t &quot;bold&quot;")).toBe('&lt;b> isn\'t "bold"');
  });
});
