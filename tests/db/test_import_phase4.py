"""Import plan Phase 4 with RLS on: a source's other email addresses become contact aliases
(shared framework, so every connector that sends them: Freshdesk, Gorgias, Help Scout,
Zoho), never taken from another contact and never merging two; a source's own ticket
statuses must be mapped before a run with tickets starts (never "open" by default); what the
credential check found is kept on the connection and shown.

A fake source stands in for each help desk's API (the importers' `build` is replaced), as in
test_imports.py. The test database is shared: every test ends its runs.
"""

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain.imports import (
    AccountInfo,
    Contact,
    SourceStatus,
)
from cedesk.helpdesk.service.imports import framework
from tests.db import test_imports
from tests.db.helpers import Sm, ok
from tests.db.test_imports import (
    SETTINGS,
    Fake,
    I,
    desk,
    end_runs,
    run_state,
    sql,
    start,
    work,
)

pytestmark = pytest.mark.db
im = test_imports.im  # the fixture

SOURCES = {  # source -> the setting its connection needs (build is faked: any value does)
    "freshdesk": {"domain": "acme"},
    "gorgias": {"domain": "acme"},
    "helpscout": {},
    "zoho": {"region": "com"},
}


class Statuses(Fake):
    """A Freshdesk-like source with statuses of its own."""

    source = "freshdesk"
    status_map: Mapping[str, str] = {"2": "open", "3": "pending", "4": "resolved"}

    def __init__(self, statuses: Sequence[SourceStatus] = (), **kw: Any) -> None:
        super().__init__(**kw)
        self.own = list(statuses)
        self.info = AccountInfo("acme.freshdesk.com")

    async def check(self) -> AccountInfo:
        return self.info

    async def custom_statuses(self) -> Sequence[SourceStatus]:
        return self.own


async def connect(
    im: AsyncClient, sm: Sm, source: Fake, name: str = "freshdesk"
) -> tuple[dict[str, Any], dict[str, Any]]:
    app = im.desk_app  # type: ignore[attr-defined]

    async def build(_: str, settings: Mapping[str, Any], secret: str | None) -> Fake:
        return source

    app.state.importers = framework.make_importers(
        SETTINGS.secret_key.get_secret_value(), app.state.store, build=build
    )
    w = await desk(im, sm)
    return w, await another(im, w, name)


async def another(im: AsyncClient, w: dict[str, Any], name: str = "freshdesk") -> dict[str, Any]:
    """A new connection in the same workspace (a finished run closes its connection)."""
    creds = {"freshdesk": {"api_key": "k-1234"}, "gorgias": {"email": "a@b.c", "api_key": "k"},
             "helpscout": {"app_id": "i", "app_secret": "s"},
             "zoho": {"client_id": "i", "client_secret": "s", "refresh_token": "r"}}  # fmt: skip
    r = await im.post(
        f"{I}/connections", headers=w["admin"],
        json={"source": name, "settings": SOURCES[name], "credentials": creds[name]},
    )  # fmt: skip
    return ok(r, 201)  # type: ignore[no-any-return]


async def aliases(sm: Sm, w: dict[str, Any]) -> dict[str, str]:
    rows = await sql(sm, w["ws"], "SELECT a.email, c.email AS owner FROM hd_contact_alias a "
                     "JOIN hd_contact c ON c.id = a.contact_id")  # fmt: skip
    return {r["email"]: r["owner"] for r in rows}


@pytest.mark.parametrize("name", sorted(SOURCES))
async def test_other_emails_become_aliases_never_taken_from_another_contact(
    im: AsyncClient, app_sessionmaker: Sm, name: str
) -> None:
    sm = app_sessionmaker
    fake = Fake()
    fake.source = name
    fake.contacts = [
        Contact("c1", "ann@example.org", "Ann",
                other_emails=("Ann.B@Example.org", "ann@example.org", "not an email")),
        Contact("c2", "bob@example.org", "Bob",
                other_emails=("ann.b@example.org", "ann@example.org", "bob.work@example.org")),
    ]  # fmt: skip
    w, conn = await connect(im, sm, fake, name)
    try:
        await sql(sm, w["ws"], "INSERT INTO hd_contact (workspace_id, email, name) "
                  "VALUES (:w, 'kept@example.org', 'Kept')", w=w["ws"])  # fmt: skip
        fake.contacts.append(
            Contact("c3", "cara@example.org", "Cara", other_emails=("kept@example.org",))
        )
        run_id = await start(im, w, conn, kinds=["contacts"])
        await work(im, sm)
        assert (await run_state(im, w, run_id))["state"] == "done"
        # Ann's other address is hers; Bob's claim on it and on Ann's own address, and Cara's
        # on a contact that was already here, are counted and change nothing.
        assert await aliases(sm, w) == {
            "ann.b@example.org": "ann@example.org",
            "bob.work@example.org": "bob@example.org",
        }
        contacts = await sql(sm, w["ws"], "SELECT email FROM hd_contact ORDER BY email")
        assert [c["email"] for c in contacts] == [
            "ann@example.org",
            "bob@example.org",
            "cara@example.org",
            "kept@example.org",
        ]  # fmt: skip  (never merged)
        (run,) = await sql(sm, w["ws"], "SELECT counts FROM hd_import_run WHERE id = :r",
                           r=run_id)  # fmt: skip
        assert run["counts"]["losses"]["alias_conflict"] == 3

        # Run again: nothing new, nothing moved, no more conflicts counted for known ones.
        again = await start(im, w, await another(im, w, name), kinds=["contacts"])
        await work(im, sm)
        assert (await run_state(im, w, again))["state"] == "done"
        assert len(await aliases(sm, w)) == 2
    finally:
        await end_runs(sm, w["ws"])


async def test_an_unmapped_custom_status_blocks_the_run_until_mapped(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    fake = Statuses([SourceStatus("6", "Waiting on Customer"), SourceStatus("7", "On hold")],
                    tickets=2)  # fmt: skip
    fake.tickets = [Fake.ticket(0, status="6"), Fake.ticket(1, status="7")]
    w, conn = await connect(im, sm, fake)
    try:
        found = ok(await im.get(f"{I}/connections/{conn['id']}/discover", headers=w["admin"]))
        assert found["statuses"] == [{"code": "6", "label": "Waiting on Customer"},
                                     {"code": "7", "label": "On hold"}]  # fmt: skip
        dry = await im.post(f"{I}/connections/{conn['id']}/dry-run", headers=w["admin"],
                            json={"status_map": {"6": "pending"}})  # fmt: skip
        assert any("On hold (7)" in x for x in ok(dry)["warnings"])
        url = f"{I}/connections/{conn['id']}/run"
        r = await im.post(url, headers=w["admin"], json={"status_map": {"6": "pending"}})
        assert r.status_code == 422 and "On hold (7)" in r.json()["error"]["message"]
        bad = await im.post(url, headers=w["admin"], json={"status_map": {"6": "waiting"}})
        assert bad.status_code == 422
        # Contacts alone don't need statuses.
        only = await start(im, w, conn, kinds=["contacts"])
        await work(im, sm)
        assert (await run_state(im, w, only))["state"] == "done"

        conn = await another(im, w)
        ok(await im.get(f"{I}/connections/{conn['id']}/discover", headers=w["admin"]))
        run_id = await start(im, w, conn, status_map={"6": "pending", "7": "resolved"})
        await work(im, sm)
        assert (await run_state(im, w, run_id))["state"] == "done"
        rows = await sql(sm, w["ws"], "SELECT subject, status FROM hd_ticket ORDER BY subject")
        assert [(t["subject"], t["status"]) for t in rows] == [
            ("Subject 0", "pending"), ("Subject 1", "resolved"),
        ]  # fmt: skip
    finally:
        await end_runs(sm, w["ws"])


async def test_a_status_added_after_discovery_fails_the_run_before_any_write(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    fake = Statuses(tickets=1)
    w, conn = await connect(im, sm, fake)
    try:
        ok(await im.get(f"{I}/connections/{conn['id']}/discover", headers=w["admin"]))
        fake.own = [SourceStatus("9", "Escalated")]  # added in the source after discovery
        run_id = await start(im, w, conn)
        await work(im, sm)
        state = await run_state(im, w, run_id)
        assert state["state"] == "failed"
        assert "Escalated (9)" in (state.get("error") or state.get("last_error") or str(state))
        assert await sql(sm, w["ws"], "SELECT id FROM hd_ticket") == []
    finally:
        await end_runs(sm, w["ws"])


async def test_the_credential_check_is_kept_and_shown(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    fake = Statuses()
    fake.info = AccountInfo(
        "acme.freshdesk.com", credential_kind="agent", admin=True,
        permissions=(("tickets", True), ("companies", False)),
        notes=("This key belongs to a person's agent account: not recommended.",),
    )  # fmt: skip
    w, conn = await connect(im, sm, fake)
    try:
        assert conn["credential_kind"] == "agent" and conn["credential_admin"] is True
        assert conn["permissions"] == [{"area": "tickets", "readable": True},
                                       {"area": "companies", "readable": False}]  # fmt: skip
        assert "not recommended" in conn["credential_notes"][0]
        (kept,) = await sql(sm, w["ws"], "SELECT settings FROM hd_import_connection "
                            "WHERE id = :c", c=conn["id"])  # fmt: skip
        assert kept["settings"]["credential_check"]["kind"] == "agent"
        # New credentials, now a service account's: the check is replaced.
        fake.info = AccountInfo("acme.freshdesk.com", credential_kind="service_account",
                                admin=False, permissions=(("tickets", True),))  # fmt: skip
        r = await im.post(f"{I}/connections/{conn['id']}/credentials", headers=w["admin"],
                         json={"credentials": {"api_key": "k-5678"}})  # fmt: skip
        updated = ok(r)
        assert updated["credential_kind"] == "service_account"
        assert updated["credential_admin"] is False
        secrets = await sql(sm, w["ws"], "SELECT settings::text AS s FROM hd_import_connection "
                            "WHERE id = :c", c=conn["id"])  # fmt: skip
        assert "k-5678" not in secrets[0]["s"] and "k-1234" not in secrets[0]["s"]
    finally:
        await end_runs(sm, w["ws"])


async def test_what_the_server_keeps_in_settings_cannot_be_sent_by_the_caller(
    im: AsyncClient, app_sessionmaker: Sm
) -> None:
    sm = app_sessionmaker
    w, _ = await connect(im, sm, Statuses())
    try:
        r = await im.post(
            f"{I}/connections", headers=w["admin"],
            json={"source": "freshdesk", "credentials": {"api_key": "k-9999"},
                  "settings": {"domain": "acme", "credential_check": "service_account",
                               "custom_statuses": "[]"}},
        )  # fmt: skip
        conn = ok(r, 201)
        assert conn["credential_kind"] is None and conn["permissions"] == []
        (row,) = await sql(sm, w["ws"], "SELECT settings FROM hd_import_connection "
                           "WHERE id = :c", c=conn["id"])  # fmt: skip
        assert set(row["settings"]) == {"domain"}
    finally:
        await end_runs(sm, w["ws"])
