"""Import plan Phase 5 with RLS on: the field plan, company metadata and historical
identities, through the real API and the worker's `run_due` (a fake source stands in for the
help desk's API, as in test_imports.py).

Checked: the dry run lists every source field with its outcome; a run is refused while a
field needs a choice; only approved fields are made, once (a rerun reuses them); an existing
field of another kind is never changed; rejected and skipped values are counted and kept;
companies keep domains, description and custom values; an unmatched assignee is kept as
historical and never becomes a member, a matched one is assigned.
"""

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain.imports import (
    AccountInfo,
    Contact,
    SourceCompany,
    SourceField,
)
from cedesk.helpdesk.service.imports import framework
from tests.db import test_imports
from tests.db.helpers import Sm, ok
from tests.db.test_imports import SETTINGS, Fake, I, desk, end_runs, sql, work

pytestmark = pytest.mark.db
im = test_imports.im  # the fixture

DEFS = [
    SourceField("contact", "21", "tier", "Customer tier", "custom_dropdown",
                (("Gold", "Gold"), ("Silver", "Silver"))),
    SourceField("contact", "22", "seats", "Seats", "custom_number"),
    SourceField("contact", "23", "code", "Account code", "nested_field"),
    SourceField("company", "31", "industry", "Industry", "custom_text"),
    SourceField("company", "32", "employees", "Employees", "custom_number"),
    SourceField("ticket", "2", "status", "Status", "default_status", default=True),
    SourceField("ticket", "10", "cf_opted", "Opted in", "custom_checkbox"),
    SourceField("ticket", "11", "cf_products", "Products", "custom_multi_select_dropdown",
                (("Mobile", "Mobile"), ("Web", "Web"))),
    SourceField("ticket", "12", "cf_order", "Order", "custom_text"),
]  # fmt: skip
PLAN = {"contact:code": "skip", "ticket:cf_opted": "select", "ticket:cf_products": "tags"}


class Fields(Fake):
    """A Freshdesk-like source with definitions and companies."""

    source = "freshdesk"
    status_map: Mapping[str, str] = {"solved": "resolved", "open": "open"}

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.defs = list(DEFS)
        self.company_list = [
            SourceCompany("7", "Acme Ltd", ("acme.example", "acme.co"), "Oldest customer",
                          {"industry": "Retail", "employees": "many", "unknown": "x"}),
        ]  # fmt: skip

    async def check(self) -> AccountInfo:
        return AccountInfo("acme.freshdesk.com")

    async def field_definitions(self) -> Sequence[SourceField]:
        return self.defs

    async def companies(self) -> Sequence[SourceCompany]:
        return self.company_list


def people() -> list[Contact]:
    return [
        Contact("c1", "ann@example.org", "Ann", organization="Acme Ltd",
                attributes={"tier": "Gold", "seats": "many", "code": "X-1", "other": "kept out"}),
        Contact("c2", "bob@example.org", "Bob", attributes={"tier": "Bronze", "seats": 4}),
    ]  # fmt: skip


def tickets() -> list[Any]:
    return [
        Fake.ticket(0, fields={"cf_opted": True, "cf_products": ["Mobile", "Web"],
                               "cf_order": "A-1"},
                    assignee_email="gone@old.example", assignee_name="Gone Agent"),
        Fake.ticket(1, fields={"cf_opted": "perhaps"}, assignee_email="asha@example.com",
                    assignee_name="Asha"),
    ]  # fmt: skip


async def connect(im: AsyncClient, sm: Sm, source: Fake) -> tuple[dict[str, Any], dict[str, Any]]:
    app = im.desk_app  # type: ignore[attr-defined]

    async def build(_: str, settings: Mapping[str, Any], secret: str | None) -> Fake:
        return source

    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build
    )
    w = await desk(im, sm)
    return w, await another(im, w)


async def another(im: AsyncClient, w: dict[str, Any]) -> dict[str, Any]:
    r = await im.post(f"{I}/connections", headers=w["admin"], json={
        "source": "freshdesk", "settings": {"domain": "acme"},
        "credentials": {"api_key": "k-1234"}})  # fmt: skip
    return ok(r, 201)  # type: ignore[no-any-return]


async def run(im: AsyncClient, sm: Sm, w: dict[str, Any], conn: dict[str, Any],
              **options: Any) -> dict[str, Any]:  # fmt: skip
    r = await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"], json=options)
    run_id = ok(r, 202)["id"]
    await work(im, sm)
    (row,) = await sql(sm, w["ws"], "SELECT state, counts, last_error FROM hd_import_run "
                       "WHERE id = :r", r=run_id)  # fmt: skip
    return dict(row)


async def test_the_plan_is_shown_decided_applied_once_and_reused(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    fake = Fields()
    fake.contacts, fake.tickets = people(), tickets()
    w, conn = await connect(im, sm, fake)
    try:
        # An existing CeDesk field "seats" of another kind: never changed, a new key is used.
        await sql(sm, w["ws"], "INSERT INTO hd_contact_field (workspace_id, key, label, kind) "
                  "VALUES (:w, 'seats', 'Seats (ours)', 'date')", w=w["ws"])  # fmt: skip

        # The dry run lists every field with its outcome.
        url = f"{I}/connections/{conn['id']}/dry-run"
        dry = ok(await im.post(url, headers=w["admin"], json={}))
        by = {f["ref"]: f for f in dry["fields"]}
        assert len(by) == len(DEFS)
        assert by["ticket:status"]["status"] == "builtin"
        assert (by["contact:tier"]["status"], by["contact:tier"]["target_kind"]) == (
            "exact", "select")  # fmt: skip
        assert by["contact:tier"]["options"] == ["Gold", "Silver"]
        assert by["contact:seats"]["target_key"] == "seats_src"
        assert by["contact:code"]["status"] == "unsupported"
        assert by["ticket:cf_opted"]["allowed"] == ["select", "text", "skip"]
        assert by["ticket:cf_products"]["allowed"] == ["text", "tags", "skip"]
        assert any("Decide what happens" in x for x in dry["warnings"])

        # A run can't start while a field needs a choice; nothing is made.
        r = await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"], json={})
        assert r.status_code == 422 and "Opted in (ticket:cf_opted)" in r.text
        bad = await im.post(f"{I}/connections/{conn['id']}/run", headers=w["admin"],
                            json={"field_plan": {**PLAN, "ticket:cf_opted": "keep"}})  # fmt: skip
        assert bad.status_code == 422
        assert await sql(sm, w["ws"], "SELECT 1 FROM hd_company_field") == []

        row = await run(im, sm, w, conn, field_plan=PLAN)
        assert row["state"] == "done", row["last_error"]

        # Only approved fields were made; the existing one is unchanged.
        made = await sql(sm, w["ws"], "SELECT key, kind, options FROM hd_contact_field "
                         "ORDER BY key")  # fmt: skip
        assert [(m["key"], m["kind"]) for m in made] == [
            ("seats", "date"), ("seats_src", "number"), ("tier", "select")]  # fmt: skip
        company_fields = await sql(sm, w["ws"], "SELECT key, kind FROM hd_company_field "
                                   "ORDER BY key")  # fmt: skip
        assert [(c["key"], c["kind"]) for c in company_fields] == [
            ("employees", "number"), ("industry", "text")]  # fmt: skip

        # Contact values: stored as approved; rejected ones counted and kept in a note.
        ann, bob = await sql(sm, w["ws"], "SELECT id, email, attributes FROM hd_contact "
                             "WHERE email IN ('ann@example.org', 'bob@example.org') "
                             "ORDER BY email")  # fmt: skip
        assert ann["attributes"] == {"tier": "Gold"}  # seats "many" rejected, code skipped
        assert bob["attributes"] == {"seats_src": 4}  # "Bronze" isn't an option
        (note,) = await sql(sm, w["ws"], "SELECT body FROM hd_contact_note WHERE "
                            "contact_id = :c", c=ann["id"])  # fmt: skip
        assert "seats: many" in note["body"]
        losses = row["counts"]["losses"]
        assert losses["field_value_rejected"] >= 3  # seats many, tier Bronze, opted perhaps
        assert losses["field_skipped"] == 1  # code

        # Companies keep domains, description and approved values; rejected ones kept.
        (acme,) = await sql(sm, w["ws"], "SELECT id, domains, description, attributes FROM "
                            "hd_company WHERE name = 'Acme Ltd'")  # fmt: skip
        assert acme["domains"] == ["acme.example", "acme.co"]
        assert acme["attributes"] == {"industry": "Retail"}
        assert acme["description"].startswith("Oldest customer")
        assert "employees: many" in acme["description"]
        shown = ok(await im.get(f"/api/v1/companies/{acme['id']}", headers=w["admin"]))
        assert shown["domains"] == ["acme.example", "acme.co"]
        assert shown["attributes"] == {"industry": "Retail"}

        # Tickets: checkbox as Yes/No, multi-select as tags, text as before; historical
        # assignee kept, never a member; the member matched by email is assigned.
        rows = await sql(sm, w["ws"], "SELECT subject, fields, tags, assignee_id FROM "
                         "hd_ticket ORDER BY subject")  # fmt: skip
        t0, t1 = rows
        assert t0["fields"]["cf_opted"] == "Yes" and t0["fields"]["cf_order"] == "A-1"
        assert "cf_products" not in t0["fields"]
        assert {"mobile", "web"} <= set(t0["tags"])
        assert t0["fields"]["source_assignee"] == "Gone Agent <gone@old.example>"
        assert t0["assignee_id"] is None
        assert t1["fields"]["source_rejected"] == "cf_opted: perhaps"
        assert str(t1["assignee_id"]) == str(w["asha_id"])
        assert "source_assignee" not in t1["fields"]
        members = await sql(sm, w["ws"], "SELECT 1 FROM member WHERE email = 'gone@old.example'")
        assert members == []

        # Again on a new connection: the same fields are reused, nothing new is made.
        again = await run(im, sm, w, await another(im, w), field_plan=PLAN)
        assert again["state"] == "done", again["last_error"]
        assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_contact_field")) == 3
        assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_company_field")) == 2
        assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_company")) == 1
        assert len(await sql(sm, w["ws"], "SELECT 1 FROM hd_ticket")) == 2
    finally:
        await end_runs(sm, w["ws"])


async def test_a_field_added_in_the_source_after_the_dry_run_fails_the_run_before_writing(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    fake = Fields()
    fake.defs = [d for d in DEFS if d.entity != "ticket"] + [DEFS[-1]]
    fake.tickets = tickets()
    w, conn = await connect(im, sm, fake)
    try:
        ok(await im.post(f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"], json={}))
        fake.defs = list(DEFS)  # a checkbox appears in the source
        row = await run(im, sm, w, conn, field_plan={"contact:code": "skip"})
        assert row["state"] == "failed" and "Opted in" in row["last_error"]
        assert await sql(sm, w["ws"], "SELECT 1 FROM hd_ticket") == []
        assert await sql(sm, w["ws"], "SELECT 1 FROM hd_contact_field") == []
    finally:
        await end_runs(sm, w["ws"])


async def test_a_source_without_definitions_is_imported_as_before(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    fake = Fake()
    fake.source = "freshdesk"
    fake.tickets = [Fake.ticket(0, fields={"opted": True})]
    w, conn = await connect(im, sm, fake)
    try:
        dry = ok(await im.post(f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"],
                               json={}))  # fmt: skip
        assert dry["fields"] == []
        row = await run(im, sm, w, conn)
        assert row["state"] == "done", row["last_error"]
        (t,) = await sql(sm, w["ws"], "SELECT fields FROM hd_ticket")
        assert t["fields"]["opted"] == "true"
    finally:
        await end_runs(sm, w["ws"])


async def test_a_reused_select_keeps_its_own_options_and_undefined_values_are_kept(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    """Review findings (1.F2): a reused select field must reject a value it doesn't have
    (not the source's options), and a value with no definition is kept and counted."""
    sm = app_sessionmaker
    fake = Fields()
    fake.contacts = [
        Contact("c3", "cy@example.org", "Cy", attributes={"tier": "Silver", "extra": "x-9"}),
    ]
    fake.tickets = []
    w, conn = await connect(im, sm, fake)
    try:
        await sql(sm, w["ws"], "INSERT INTO hd_contact_field (workspace_id, key, label, kind, "
                  "options) VALUES (:w, 'tier', 'Tier (ours)', 'select', '[\"Gold\"]')",
                  w=w["ws"])  # fmt: skip
        ok(await im.post(f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"], json={}))
        row = await run(im, sm, w, conn, kinds=["contacts"], field_plan=PLAN)
        assert row["state"] == "done", row["last_error"]
        (cy,) = await sql(sm, w["ws"], "SELECT id, attributes FROM hd_contact WHERE email = "
                          "'cy@example.org'")  # fmt: skip
        assert "tier" not in cy["attributes"]  # Silver isn't one of OUR options
        (note,) = await sql(sm, w["ws"], "SELECT body FROM hd_contact_note WHERE "
                            "contact_id = :c", c=cy["id"])  # fmt: skip
        assert "tier: Silver" in note["body"]
        assert "extra (no field definition): x-9" in note["body"]
        # 2 for Cy, and the company's rejected values (counted since the final review).
        assert row["counts"]["losses"]["field_value_rejected"] == 4
        (field,) = await sql(sm, w["ws"], "SELECT label, options FROM hd_contact_field "
                             "WHERE key = 'tier'")  # fmt: skip
        assert field == {"label": "Tier (ours)", "options": ["Gold"]}  # never changed
    finally:
        await end_runs(sm, w["ws"])


async def test_rejected_company_values_are_counted_and_kept_on_an_existing_company(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    """Final pre-push review: they were not counted, and dropped when the company already
    had a description."""
    sm = app_sessionmaker
    fake = Fields()
    fake.contacts, fake.tickets = [], []
    w, conn = await connect(im, sm, fake)
    try:
        await sql(sm, w["ws"], "INSERT INTO hd_company (workspace_id, name, description) "
                  "VALUES (:w, 'Acme Ltd', 'Ours already')", w=w["ws"])  # fmt: skip
        ok(await im.post(f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"], json={}))
        row = await run(im, sm, w, conn, kinds=["contacts"], field_plan=PLAN)
        assert row["state"] == "done", row["last_error"]
        assert row["counts"]["losses"]["field_value_rejected"] >= 1
        (acme,) = await sql(sm, w["ws"], "SELECT description FROM hd_company "
                            "WHERE name = 'Acme Ltd'")  # fmt: skip
        assert acme["description"].startswith("Ours already")
        assert "employees: many" in acme["description"]
        again = await run(im, sm, w, await another(im, w), kinds=["contacts"], field_plan=PLAN)
        assert again["state"] == "done", again["last_error"]
        (acme,) = await sql(sm, w["ws"], "SELECT description FROM hd_company "
                            "WHERE name = 'Acme Ltd'")  # fmt: skip
        assert acme["description"].count("employees: many") == 1  # once, on a rerun too
    finally:
        await end_runs(sm, w["ws"])
