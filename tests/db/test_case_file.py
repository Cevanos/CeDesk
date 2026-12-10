"""Case-file ZIP exports through the real API with RLS enabled."""

import hashlib
import inspect
import io
import json
import zipfile
from typing import Any, cast

import pytest
from httpx import AsyncClient, Response

from cedesk.helpdesk.domain import case_file as rules
from cedesk.helpdesk.service import case_file as service
from tests.db.helpers import Sm, ok
from tests.db.inbox_helpers import T, as_, audit, desk, sql, ticket

pytestmark = pytest.mark.db


def path(ticket_id: str) -> str:
    return f"{T}/{ticket_id}/case-file"


def unzip(response: Response) -> tuple[zipfile.ZipFile, dict[str, Any], dict[str, Any]]:
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    case = json.loads(archive.read("case.json"))
    manifest = json.loads(archive.read("manifest.json"))
    return archive, case, manifest


async def upload(
    client: AsyncClient,
    headers: dict[str, str],
    ticket_id: str,
    name: str,
    content: bytes,
) -> str:
    response = await client.post(
        f"{T}/{ticket_id}/attachments",
        params={"name": name},
        content=content,
        headers={**headers, "Content-Type": "text/plain"},
    )
    return str(ok(response, 201)["id"])


async def add_message(
    client: AsyncClient,
    headers: dict[str, str],
    ticket_id: str,
    kind: str,
    body: str,
    attachment_ids: list[str] | None = None,
) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        ok(
            await client.post(
                f"{T}/{ticket_id}/messages",
                headers=headers,
                json={"kind": kind, "body": body, "attachment_ids": attachment_ids or []},
            ),
            201,
        ),
    )


async def rich_ticket(
    client: AsyncClient, sm: Sm, *, subject: str = "Damaged parcel"
) -> dict[str, Any]:
    w = await desk(client, sm)
    made = ok(
        await client.post(
            T,
            headers=w["h"],
            json={
                "subject": subject,
                "description": "CUSTOMER-PUBLIC",
                "team_id": w["teams"]["Billing"],
                "assignee_id": w["ids"]["Neha"],
                "contact": {"email": "case@example.org", "name": "Case Customer"},
            },
        ),
        201,
    )
    ticket_id = str(made["id"])
    neha = await as_(client, w, "Neha")
    reply_file = await upload(client, neha, ticket_id, "public.txt", b"public bytes")
    note_file = await upload(client, neha, ticket_id, "internal.txt", b"internal bytes")
    reply = await add_message(client, neha, ticket_id, "reply", "AGENT-PUBLIC", [reply_file])
    await add_message(client, neha, ticket_id, "note", "NOTE-SECRET", [note_file])
    await sql(
        sm,
        w["ws"],
        "UPDATE hd_message SET email = CAST(:headers AS jsonb) WHERE id = :message",
        headers=json.dumps(
            {
                "from": "support@example.test",
                "to": ["case@example.org"],
                "subject": "Re: damaged parcel",
            }
        ),
        message=reply["id"],
    )
    ok(
        await client.post(f"{T}/{ticket_id}/tasks", headers=neha, json={"text": "TASK-SECRET"}),
        201,
    )
    ok(
        await client.post(
            f"{T}/{ticket_id}/time",
            headers=neha,
            json={"minutes": 12, "note": "TIME-SECRET", "billable": True},
        ),
        201,
    )
    ok(
        await client.post(
            f"{T}/{ticket_id}/approvals",
            headers=neha,
            json={"approver_id": w["ids"]["Sam"], "what": "APPROVAL-SECRET"},
        ),
        201,
    )
    linked = await ticket(client, w, "LinkedCase", "Shipping", "Ravi")
    ok(
        await client.post(f"{T}/{ticket_id}/links", headers=neha, json={"ticket_id": linked}),
        201,
    )
    return w | {
        "ticket_id": ticket_id,
        "neha_headers": neha,
        "reply_file": reply_file,
        "note_file": note_file,
    }


async def test_shareable_zip_contains_only_the_public_record(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await rich_ticket(client, app_sessionmaker)
    archive, case, manifest = unzip(
        await client.post(path(w["ticket_id"]), headers=w["neha_headers"], json={})
    )

    names = set(archive.namelist())
    assert {"case.html", "case.json", "manifest.json"} <= names
    assert len([name for name in names if name.startswith("files/")]) == 1
    assert (
        archive.read(next(name for name in names if name.startswith("files/"))) == b"public bytes"
    )
    dumped = json.dumps(case)
    for secret in ("NOTE-SECRET", "TASK-SECRET", "TIME-SECRET", "APPROVAL-SECRET"):
        assert secret not in dumped
    assert {message["kind"] for message in case["messages"]} == {"customer", "agent"}
    assert "tags" not in case["ticket"] and "fields" not in case["ticket"]
    assert "sections" not in case and "email" not in dumped
    assert all(member_id not in dumped for member_id in w["ids"].values())
    assert [row["name"] for row in manifest["files"]] == ["public.txt"]


@pytest.mark.parametrize("who", ["Admin", "Sam"])
async def test_internal_zip_contains_the_complete_working_record(
    client: AsyncClient, app_sessionmaker: Sm, who: str
) -> None:
    w = await rich_ticket(client, app_sessionmaker)
    headers = await as_(client, w, who)
    archive, case, manifest = unzip(
        await client.post(path(w["ticket_id"]), headers=headers, json={"mode": "internal"})
    )

    assert len([name for name in archive.namelist() if name.startswith("files/")]) == 2
    by_kind = {message["kind"]: message for message in case["messages"]}
    assert by_kind["note"]["text"] == "NOTE-SECRET"
    assert by_kind["system"]
    assert by_kind["agent"]["email"]["from"] == "support@example.test"
    assert {"tags", "fields"} <= case["ticket"].keys()
    sections = case["sections"]
    assert sections["tasks"][0]["text"] == "TASK-SECRET"
    assert sections["time_log"]["entries"][0]["note"] == "TIME-SECRET"
    assert sections["approvals"][0]["what"] == "APPROVAL-SECRET"
    assert sections["related"]["links"] and sections["sla"]
    assert all(row["included"] for row in manifest["files"])


async def test_html_escaping_end_to_end(client: AsyncClient, app_sessionmaker: Sm) -> None:
    bad = "<script>alert(1)</script>"
    w = await desk(client, app_sessionmaker)
    made = ok(
        await client.post(
            T,
            headers=w["h"],
            json={
                "subject": bad,
                "description": "safe customer line",
                "contact": {"email": "escape@example.org", "name": "Escape"},
            },
        ),
        201,
    )
    await add_message(client, w["h"], made["id"], "reply", bad)

    archive, _, _ = unzip(await client.post(path(made["id"]), headers=w["h"], json={}))
    html = archive.read("case.html").decode()
    assert "<script" not in html and "&lt;script&gt;" in html


async def test_manifest_accounts_for_blocked_and_unattached_files(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await ticket(client, w, "Files", "Billing", "Neha")
    infected = await upload(client, w["h"], made, "infected.txt", b"bad")
    erased = await upload(client, w["h"], made, "erased.txt", b"gone")
    clean = await upload(client, w["h"], made, "clean.txt", b"real content")
    orphan = await upload(client, w["h"], made, "draft.txt", b"draft")
    await add_message(client, w["h"], made, "reply", "Files", [infected, erased, clean])
    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_attachment SET scan_status = CASE id WHEN :infected THEN 'infected' "
        "WHEN :erased THEN 'erased' ELSE scan_status END WHERE id IN (:infected, :erased)",
        infected=infected,
        erased=erased,
    )

    _, _, internal = unzip(await client.post(path(made), headers=w["h"], json={"mode": "internal"}))
    files = {row["name"]: row for row in internal["files"]}
    assert (
        files["infected.txt"] | {"included": False, "reason": "infected"} == files["infected.txt"]
    )
    assert files["erased.txt"] | {"included": False, "reason": "erased"} == files["erased.txt"]
    assert files["clean.txt"]["sha256"] == hashlib.sha256(b"real content").hexdigest()
    assert files["draft.txt"]["message_id"] is None
    assert files["draft.txt"]["reason"] == "not attached to a message"

    _, _, shareable = unzip(await client.post(path(made), headers=w["h"], json={}))
    omitted = next(
        row
        for row in shareable["omitted_sections"]
        if row["section"] == "files not attached to a public message"
    )
    assert omitted["count"] == 1
    assert "draft.txt" not in json.dumps(shareable)
    assert orphan not in json.dumps(shareable)


async def test_message_and_file_caps(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    too_many = await ticket(client, w, "TooMany", "Billing", "Neha")
    for number in range(4):
        await add_message(client, w["h"], too_many, "reply", f"reply {number}")
    monkeypatch.setattr(rules, "MAX_MESSAGES", 3)
    assert (await client.post(path(too_many), headers=w["h"], json={})).status_code == 413

    monkeypatch.setattr(rules, "MAX_MESSAGES", 5_000)
    limited = await ticket(client, w, "LimitedFiles", "Billing", "Neha")
    one = await upload(client, w["h"], limited, "one.txt", b"one")
    two = await upload(client, w["h"], limited, "two.txt", b"two")
    await add_message(client, w["h"], limited, "reply", "one", [one])
    await add_message(client, w["h"], limited, "reply", "two", [two])
    monkeypatch.setattr(rules, "MAX_FILES", 1)
    _, _, manifest = unzip(await client.post(path(limited), headers=w["h"], json={}))
    assert sum(row["included"] for row in manifest["files"]) == 1
    assert [row["reason"] for row in manifest["files"] if not row["included"]] == ["file limit"]

    blocked = await ticket(client, w, "BlockedFirst", "Billing", "Neha")
    bad = await upload(client, w["h"], blocked, "bad.txt", b"bad")
    good = await upload(client, w["h"], blocked, "good.txt", b"good")
    await add_message(client, w["h"], blocked, "reply", "bad", [bad])
    await add_message(client, w["h"], blocked, "reply", "good", [good])
    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_attachment SET scan_status = 'infected', created_at = now() - interval '1 hour' "
        "WHERE id = :attachment",
        attachment=bad,
    )
    _, _, manifest = unzip(await client.post(path(blocked), headers=w["h"], json={}))
    files = {row["name"]: row for row in manifest["files"]}
    assert files["bad.txt"]["reason"] == "infected"
    assert files["good.txt"]["included"] is True


async def test_include_files_false_accounts_for_every_file_without_bytes(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await ticket(client, w, "NoBytes", "Billing", "Neha")
    attachment = await upload(client, w["h"], made, "receipt.txt", b"receipt")
    await add_message(client, w["h"], made, "reply", "Receipt", [attachment])

    archive, _, manifest = unzip(
        await client.post(path(made), headers=w["h"], json={"include_files": False})
    )
    assert not any(name.startswith("files/") for name in archive.namelist())
    assert [(row["included"], row["reason"]) for row in manifest["files"]] == [
        (False, "not requested")
    ]


async def test_export_rights_scope_and_tenancy(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    made = await ticket(client, w, "Rights", "Billing", "Neha")
    meena = await as_(client, w, "Meena")
    neha = await as_(client, w, "Neha")
    sam = await as_(client, w, "Sam")
    for mode in ("shareable", "internal"):
        assert (
            await client.post(path(made), headers=meena, json={"mode": mode})
        ).status_code == 403
    assert (await client.post(path(made), headers=neha, json={})).status_code == 200
    assert (
        await client.post(path(made), headers=neha, json={"mode": "internal"})
    ).status_code == 403
    assert (
        await client.post(path(made), headers=sam, json={"mode": "internal"})
    ).status_code == 200

    other = await desk(client, app_sessionmaker)
    assert (await client.post(path(made), headers=other["h"], json={})).status_code == 404

    role = ok(
        await client.post(
            "/api/v1/roles",
            headers=w["h"],
            json={
                "name": "Billing export",
                "reply": True,
                "scope": "team_only",
                "team_id": w["teams"]["Billing"],
            },
        ),
        201,
    )
    ok(
        await client.patch(
            f"/api/v1/members/{w['ids']['Ravi']}",
            headers=w["h"],
            json={"role": "custom", "role_id": role["id"]},
        )
    )
    ravi = await as_(client, w, "Ravi")
    shipping = await ticket(client, w, "ShippingOnly", "Shipping", None)
    assert (await client.post(path(shipping), headers=ravi, json={})).status_code == 404


async def test_erased_and_demo_are_refused_but_merged_exports(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    erased = await ticket(client, w, "Erased", "Billing", "Neha")
    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_contact SET erased_at = now() WHERE id = "
        "(SELECT contact_id FROM hd_ticket WHERE id = :ticket)",
        ticket=erased,
    )
    assert (await client.post(path(erased), headers=w["h"], json={})).status_code == 409

    demo = await ticket(client, w, "Demo", "Billing", "Neha")
    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_ticket SET source = 'demo' WHERE id = :ticket",
        ticket=demo,
    )
    assert (await client.post(path(demo), headers=w["h"], json={})).status_code == 409

    merged = await ticket(client, w, "Merged", "Billing", "Neha")
    target = await ticket(client, w, "Target", "Billing", "Neha")
    await sql(
        app_sessionmaker,
        w["ws"],
        "UPDATE hd_ticket SET merged_into_id = :target WHERE id = :ticket",
        target=target,
        ticket=merged,
    )
    assert (await client.post(path(merged), headers=w["h"], json={})).status_code == 200


async def test_audit_records_counts_without_message_text(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await ticket(client, w, "Audit", "Billing", "Neha")
    await add_message(client, w["h"], made, "reply", "SECRET MESSAGE TEXT")
    assert (await client.post(path(made), headers=w["h"], json={})).status_code == 200

    entries = [
        entry
        for entry in await audit(client, w, "tickets")
        if entry["action"] == "case_file_exported"
    ]
    assert len(entries) == 1
    assert entries[0]["detail"] == {"mode": "shareable", "messages": 1, "files": 0, "omitted": 0}
    assert "SECRET MESSAGE TEXT" not in json.dumps(entries[0])


async def test_eleventh_export_in_an_hour_is_rate_limited(
    client: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await ticket(client, w, "Rate", "Billing", "Neha")
    codes = [
        (await client.post(path(made), headers=w["h"], json={})).status_code for _ in range(11)
    ]
    assert codes[:10] == [200] * 10 and codes[10] == 429


def test_export_source_does_not_lock_the_contact_row() -> None:
    """Source guard: the potentially long ZIP build must not hold a customer-row lock."""
    source = inspect.getsource(service.export).lower()
    assert "for update" not in source
    assert "hd_contact" not in source


async def test_scanned_row_cap(
    client: AsyncClient, app_sessionmaker: Sm, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = await desk(client, app_sessionmaker)
    made = await ticket(client, w, "ScanCap", "Billing", "Neha")
    for number in range(4):
        await add_message(client, w["h"], made, "note", f"note {number}")
    monkeypatch.setattr(rules, "MAX_SCANNED", 3)
    response = await client.post(path(made), headers=w["h"], json={"mode": "internal"})
    assert response.status_code == 413
