"""PR #146 follow-ups: v1 clients that send or read a contact's `organization` keep working
(it is the company's name now); a company name matches one saved with other spaces; the
contact CSV import reports rows over the company limit the same way in a dry run and in the
run, without calling them errors."""

from typing import Any

import pytest
from httpx import AsyncClient

from cedesk.helpdesk.domain import companies as company_rules
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import desk, sql
from tests.db.test_contact_csv import upload
from tests.db.test_contacts import C, customer

pytestmark = pytest.mark.db

CO = "/api/v1/companies"


async def names(client: AsyncClient, h: dict[str, str]) -> list[str]:
    return sorted(x["name"] for x in ok(await client.get(CO, headers=h))["items"])


async def test_old_clients_still_send_and_read_organization(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    made = ok(
        await client.post(C, headers=w["h"], json={"email": "a@x.test", "organization": " Acme "}),
        201,
    )
    assert (made["company"]["name"], made["organization"]) == ("Acme", "Acme")
    both = {"email": "b@x.test", "organization": "Acme", "company_id": made["company_id"]}
    assert (await client.post(C, headers=w["h"], json=both)).status_code == 422
    # The same name, other case: the same company.
    again = ok(
        await client.post(C, headers=w["h"], json={"email": "c@x.test", "organization": "ACME"}),
        201,
    )
    assert again["company_id"] == made["company_id"]
    ana, ticket = await customer(client, w, "Ana", "ana@x.test")
    profile = f"{C}/{ana}/profile"
    moved = ok(await client.patch(profile, headers=w["h"], json={"organization": "Beta"}))
    assert moved["company"]["name"] == "Beta"
    row = next(x for x in ok(await client.get(C, headers=w["h"]))["contacts"] if x["id"] == ana)
    assert row["organization"] == "Beta"
    card = ok(await client.get(f"/api/v1/tickets/{ticket}", headers=w["h"]))["contact"]
    assert card["organization"] == "Beta"
    cleared = ok(await client.patch(profile, headers=w["h"], json={"organization": None}))
    assert cleared["company"] is None
    assert ok(await client.get(f"{C}/{ana}", headers=w["h"]))["organization"] is None
    assert await names(client, w["h"]) == ["Acme", "Beta"]


async def test_a_name_saved_with_other_spaces_is_the_same_company(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    await sql(
        app_sessionmaker,
        w["ws"],
        "INSERT INTO hd_company (workspace_id, name) VALUES (:w, 'Acme  Corp')",
        w=w["ws"],
    )
    data = "Email,Company\nana@x.test,Acme Corp\nbo@x.test,acme\u00a0corp\n"
    assert ok(await upload(client, w["h"], data, dry_run="false"))["created"] == 2
    assert await names(client, w["h"]) == ["Acme  Corp"]
    taken = await client.post(CO, headers=w["h"], json={"name": "ACME CORP"})
    assert taken.status_code == 409


async def test_the_company_limit_in_a_csv_dry_run_and_the_run(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: Any
) -> None:
    monkeypatch.setattr(company_rules, "MAX_COMPANIES", 1)
    w = await desk(client, app_sessionmaker)
    await customer(client, w, "Ana", "ana@x.test")
    data = "Email,Company\nana@x.test,One\nbo@x.test,Two\ncy@x.test,one\n"
    counts = ("created", "updated", "error_count", "companies_skipped")
    dry = ok(await upload(client, w["h"], data))
    assert tuple(dry[k] for k in counts) == (2, 1, 0, 1)
    run = ok(await upload(client, w["h"], data, dry_run="false"))
    assert tuple(run[k] for k in counts) == (2, 1, 0, 1)
    assert await names(client, w["h"]) == ["One"]
    # A row whose only change is a company there's no room for changes nothing.
    full = "Email,Company\nana@x.test,Three\n"
    over = ok(await upload(client, w["h"], full, dry_run="false", on_existing="overwrite"))
    assert (over["updated"], over["unchanged"], over["companies_skipped"]) == (0, 1, 1)
