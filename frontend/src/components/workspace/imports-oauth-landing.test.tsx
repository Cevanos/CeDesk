import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { ImportsView } from "@/components/workspace/imports-view";
import { renderWithProviders } from "@/test/render";

afterEach(() => window.history.replaceState(null, "", "/"));

describe("landing on a sign-in result link", () => {
  it("shows success only after the finish request", async () => {
    window.history.replaceState(
      null,
      "",
      "/settings/imports?import_oauth=connected&source=zoho&connection=..%2F..%2Fx",
    );
    renderWithProviders(<ImportsView />);
    expect(await screen.findByText(/didn't answer in time/)).toBeInTheDocument();
    expect(screen.queryByText(/is connected/)).toBeNull();
    expect(window.location.search).toBe("");
  });
});
