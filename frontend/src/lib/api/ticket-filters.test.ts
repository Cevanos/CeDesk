import { describe, expect, it } from "vitest";

import {
  filtersFromParams,
  filtersToView,
  listQuery,
  viewFiltersFromApi,
  viewFiltersToApi,
} from "@/lib/api/ticket-filters";

const params = (s: string) => new URLSearchParams(s);

describe("filtersFromParams", () => {
  it("has sensible defaults", () => {
    expect(filtersFromParams(params(""))).toEqual({
      status: "open",
      scope: "everyone",
      priority: "",
      team: "",
      company_id: "",
      q: "",
      imported: "",
      sort: "priority",
      snoozed: "",
      waiting: "",
    });
  });

  it("reads valid values", () => {
    expect(
      filtersFromParams(
        params("status=resolved&scope=mine&priority=urgent&sort=newest&team=t1&q=refund"),
      ),
    ).toEqual({
      status: "resolved",
      scope: "mine",
      priority: "urgent",
      team: "t1",
      company_id: "",
      q: "refund",
      imported: "",
      sort: "newest",
      snoozed: "",
      waiting: "",
    });
  });

  it("ignores junk so it never reaches the API", () => {
    const f = filtersFromParams(
      params("status=deleted&scope=root&priority=%3Cscript%3E&sort=random"),
    );
    expect(f).toMatchObject({ status: "open", scope: "everyone", priority: "", sort: "priority" });
  });

  it("reads the Waiting tab and its sort, and ignores other waiting values", () => {
    expect(filtersFromParams(params("waiting=true&sort=waiting"))).toMatchObject({
      waiting: "true",
      sort: "waiting",
    });
    expect(filtersFromParams(params("waiting=yes")).waiting).toBe("");
    // A view may hold waiting=false ("leave them out"): kept, and the status still sent.
    const hidden = filtersFromParams(params("waiting=false&status=pending"));
    expect(hidden.waiting).toBe("false");
    expect(listQuery(hidden)).toMatchObject({ status: "pending", waiting: "false" });
  });
});

describe("listQuery", () => {
  it("sends no status in the Waiting tab (it spans Open and Pending)", () => {
    const waiting = listQuery(filtersFromParams(params("waiting=true&status=open&sort=waiting")));
    expect(waiting).not.toHaveProperty("status");
    expect(waiting).toMatchObject({ waiting: "true", sort: "waiting" });
  });

  it("keeps the status everywhere else", () => {
    expect(listQuery(filtersFromParams(params("status=pending")))).toMatchObject({
      status: "pending",
    });
  });
});

describe("saved-view filters", () => {
  it("saves the Waiting tab without a status", () => {
    expect(filtersToView(filtersFromParams(params("waiting=true&sort=waiting")))).toEqual({
      waiting: "true",
      sort: "waiting",
    });
  });

  it("sends snoozed and waiting as booleans, the rest as text", () => {
    expect(
      viewFiltersToApi({ status: "pending", snoozed: "true", waiting: "false", q: "true" }),
    ).toEqual({ status: "pending", snoozed: true, waiting: false, q: "true" });
  });

  it("reads booleans back as the URL's text", () => {
    expect(viewFiltersFromApi({ waiting: true, snoozed: false, sort: "waiting" })).toEqual({
      waiting: "true",
      snoozed: "false",
      sort: "waiting",
    });
  });
});
