"""Connecting a support address to Microsoft 365 through the real API with RLS on, against a
fake Microsoft. The point of these tests is the proof of ownership: a callback that is forged,
from the wrong company, or for a mailbox the app cannot open saves nothing."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text

from cedesk.db import workspace_session
from cedesk.helpdesk.domain import microsoft as rules
from cedesk.main import create_app
from cedesk.microsoft_client import MicrosoftError
from cedesk.settings import MailBackend, Settings
from tests.db.helpers import Sm, ok
from tests.db.test_email_out import A, address, desk, email_ticket, queued, reply

pytestmark = pytest.mark.db

TENANT_A = "aaaaaaaa-1111-2222-3333-444444444444"
TENANT_B = "bbbbbbbb-1111-2222-3333-444444444444"
CLIENT_ID = "app-id"
EXCHANGE_ADMIN = "29232cdf-9323-42fd-ade2-1d097af3e4de"
SETTINGS = Settings(
    sign_in_limit=100_000,
    microsoft_client_id=CLIENT_ID,
    microsoft_client_secret=SecretStr("shh"),
    api_url="https://api.test",
    app_url="https://app.test",
    mail_backend=MailBackend.smtp,
    smtp_host="localhost",
    mail_from_address="noreply@cedesk.test",
)
KEY = SETTINGS.secret_key.get_secret_value()


class FakeMicrosoft:
    """Microsoft as the tests need it: which company owns a domain, what each one-time code
    proves, and whether the app can open a mailbox."""

    def __init__(self) -> None:
        self.tenants: dict[str, str] = {}
        self.codes: dict[str, rules.IdClaims] = {}
        self.no_access = False
        self.checked: list[tuple[str, str]] = []

    async def tenant_for_domain(self, domain: str) -> str | None:
        return self.tenants.get(domain)

    async def exchange_code(self, code: str, redirect_uri: str) -> rules.IdClaims:
        if code not in self.codes:
            raise MicrosoftError("Microsoft answered 400 invalid_grant", kind="permanent")
        return self.codes.pop(code)  # a code works once

    async def check_mailbox(
        self, tenant_id: str, mailbox: str, *, owner_id: str | None = None
    ) -> None:
        self.checked.append((tenant_id, mailbox))
        if self.no_access:
            raise MicrosoftError("Microsoft answered 403", kind="access")

    async def start_delta(self, tenant_id: str, mailbox: str, since: datetime) -> str:
        return "https://graph.microsoft.com/v1.0/users/x/mailFolders/inbox/messages/delta?t=1"


@pytest.fixture
async def ms() -> FakeMicrosoft:
    return FakeMicrosoft()


@pytest.fixture
async def mc(app_sessionmaker: Sm, ms: FakeMicrosoft) -> AsyncIterator[AsyncClient]:
    app = create_app(SETTINGS)
    app.state.sessionmaker = app_sessionmaker
    app.state.microsoft = ms
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


async def connections(sm: Sm, ws: UUID) -> list[Any]:
    async with workspace_session(sm, ws) as s:
        result = await s.execute(text("SELECT * FROM hd_email_connection"))
        return list(result.mappings().all())


async def start(mc: AsyncClient, ms: FakeMicrosoft, w: dict[str, Any], who: str = "support") -> Any:
    """A desk whose domain is on Microsoft company A, with one address."""
    w["tenant"] = str(uuid4())  # a company per test: one company, one workspace
    ms.tenants[w["domain"]] = w["tenant"]
    return await address(mc, w, who)


async def consent_url(mc: AsyncClient, w: dict[str, Any], address_id: str) -> str:
    started = ok(await mc.post(f"{A}/{address_id}/microsoft/connect", headers=w["h"]))
    url: str = started["authorize_url"]
    assert url.startswith(f"https://login.microsoftonline.com/{w['tenant']}/v2.0/adminconsent?")
    return url


async def sign_in_leg(mc: AsyncClient, consent: str, **extra: str) -> tuple[str, str]:
    """Microsoft sends the admin back to us after the approval; returns (state, nonce) of
    the sign-in we send them to next."""
    args = {"admin_consent": "True", "tenant": TENANT_A, "state": query(consent)["state"], **extra}
    r = await mc.get("/api/v1/microsoft/consent", params=args)
    assert r.status_code == 303
    where = r.headers["location"]
    assert where.startswith(
        "https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize?"
    )
    q = query(where)
    return q["state"], q["nonce"]


async def callback(mc: AsyncClient, **params: str) -> dict[str, str]:
    r = await mc.get("/api/v1/microsoft/callback", params=params)
    assert r.status_code == 303
    assert r.headers["location"].startswith("https://app.test/settings/email?")
    return query(r.headers["location"])


async def connect_fully(
    mc: AsyncClient,
    ms: FakeMicrosoft,
    w: dict[str, Any],
    address_id: str,
    *,
    tenant: str | None = None,
) -> dict[str, str]:
    consent = await consent_url(mc, w, address_id)
    state, nonce = await sign_in_leg(mc, consent)
    ms.codes["good"] = rules.IdClaims(
        tenant_id=tenant or w["tenant"],
        audience=CLIENT_ID,
        nonce=nonce,
        directory_roles=(EXCHANGE_ADMIN,),
    )
    return await callback(mc, state=state, code="good")


async def test_same_tenant_without_mailbox_proof_is_refused(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    state, nonce = await sign_in_leg(mc, await consent_url(mc, w, support["id"]))
    ms.codes["employee"] = rules.IdClaims(tenant_id=w["tenant"], audience=CLIENT_ID, nonce=nonce)
    got = await callback(mc, state=state, code="employee")
    assert got["microsoft"] == "no_access"
    assert not ms.checked and not await connections(app_sessionmaker, w["ws"])


@pytest.mark.parametrize("removed", [False, True])
async def test_callback_rechecks_the_ce_desk_admin(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm, removed: bool
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    state, nonce = await sign_in_leg(mc, await consent_url(mc, w, support["id"]))
    member = rules.read_state(KEY, state, "sign_in", now=datetime.now(UTC)).member_id
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        await s.execute(
            text(
                "UPDATE member SET is_active = false WHERE id = :id"
                if removed
                else "UPDATE member SET role = 'agent' WHERE id = :id"
            ),
            {"id": member},
        )
    ms.codes["good"] = rules.IdClaims(
        w["tenant"], CLIENT_ID, nonce, directory_roles=(EXCHANGE_ADMIN,)
    )
    assert (await callback(mc, state=state, code="good"))["microsoft"] == "expired"
    assert not await connections(app_sessionmaker, w["ws"])


async def test_it_is_off_without_a_client_id(client: AsyncClient, app_sessionmaker: Sm) -> None:
    w = await desk(client, app_sessionmaker)
    found = ok(await client.get("/api/v1/email/microsoft", headers=w["h"]))
    assert found["available"] is False and "isn't set up" in found["reason"]
    support = await address(client, w, "support")
    r = await client.post(f"{A}/{support['id']}/microsoft/connect", headers=w["h"])
    assert r.status_code == 409


async def test_it_is_available_when_the_server_is_set_up(
    mc: AsyncClient, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    found = ok(await mc.get("/api/v1/email/microsoft", headers=w["h"]))
    assert found == {"available": True, "reason": None}
    assert (await mc.get("/api/v1/email/microsoft", headers=w["agent"])).status_code == 403


async def test_the_whole_flow_connects_the_address(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    done = await connect_fully(mc, ms, w, support["id"])
    assert done == {"microsoft": "connected", "address": support["id"]}
    assert ms.checked == [(w["tenant"], support["address"])]

    [row] = await connections(app_sessionmaker, w["ws"])
    assert (row["tenant_id"], row["mailbox"], row["status"]) == (
        w["tenant"], support["address"], "connected",
    )  # fmt: skip
    assert row["delta_link"].startswith("https://graph.microsoft.com/")

    [listed] = ok(await mc.get(A, headers=w["h"]))
    assert listed["microsoft"]["status"] == "connected"
    assert listed["forward_to"] is None
    audit = ok(await mc.get("/api/v1/audit", headers=w["h"]))
    assert any(e["action"] == "microsoft_connected" for e in audit["entries"])

    again = await mc.post(f"{A}/{support['id']}/microsoft/connect", headers=w["h"])
    assert again.status_code == 409  # already connected


async def test_a_forged_callback_with_only_query_parameters_saves_nothing(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    for params in (
        {"admin_consent": "True", "tenant": TENANT_A, "state": "x"},
        {"state": "nope.nope", "code": "anything"},
        {},
    ):
        assert (await callback(mc, **params))["microsoft"] == "expired"
    # the consent leg alone never connects, even with the right state and a spoofed tenant
    consent = await consent_url(mc, w, support["id"])
    await sign_in_leg(mc, consent, tenant=TENANT_B)
    assert await connections(app_sessionmaker, w["ws"]) == []


async def test_a_consent_state_is_not_a_sign_in_state(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    consent = await consent_url(mc, w, support["id"])
    ms.codes["good"] = rules.IdClaims(tenant_id=w["tenant"], audience=CLIENT_ID, nonce="n")
    result = await callback(mc, state=query(consent)["state"], code="good")
    assert result["microsoft"] == "expired"
    assert await connections(app_sessionmaker, w["ws"]) == []


async def test_a_sign_in_from_another_company_is_refused(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    """The attack: another company's admin signs in against an address on company A's domain."""
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    done = await connect_fully(mc, ms, w, support["id"], tenant=TENANT_B)
    assert done["microsoft"] == "wrong_tenant"
    assert ms.checked == []  # the mailbox was never even opened
    assert await connections(app_sessionmaker, w["ws"]) == []


async def test_a_sign_in_with_the_wrong_nonce_or_app_is_refused(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    consent = await consent_url(mc, w, support["id"])
    state, nonce = await sign_in_leg(mc, consent)
    ms.codes["a"] = rules.IdClaims(tenant_id=w["tenant"], audience=CLIENT_ID, nonce="other")
    assert (await callback(mc, state=state, code="a"))["microsoft"] == "denied"
    ms.codes["b"] = rules.IdClaims(tenant_id=w["tenant"], audience="other-app", nonce=nonce)
    assert (await callback(mc, state=state, code="b"))["microsoft"] == "denied"
    assert (await callback(mc, state=state, code="unknown"))["microsoft"] == "denied"
    assert (await callback(mc, state=state, error="access_denied"))["microsoft"] == "denied"
    assert await connections(app_sessionmaker, w["ws"]) == []


async def test_a_mailbox_the_app_cannot_open_is_not_connected(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    ms.no_access = True
    assert (await connect_fully(mc, ms, w, support["id"]))["microsoft"] == "no_access"
    assert await connections(app_sessionmaker, w["ws"]) == []


async def test_the_admin_denying_it_connects_nothing(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    consent = await consent_url(mc, w, support["id"])
    denied = {"error": "access_denied", "state": query(consent)["state"]}
    r = await mc.get("/api/v1/microsoft/consent", params=denied)
    assert query(r.headers["location"])["microsoft"] == "denied"


async def test_an_old_consent_link_has_expired(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    token, _ = rules.sign_state(
        KEY, "consent", workspace_id=w["ws"], address_id=UUID(support["id"]),
        member_id=w["ws"], now=datetime.now(UTC) - timedelta(hours=25),
    )  # fmt: skip
    r = await mc.get("/api/v1/microsoft/consent",
                     params={"admin_consent": "True", "state": token})  # fmt: skip
    assert query(r.headers["location"])["microsoft"] == "expired"


async def test_only_company_addresses_on_microsoft_can_start(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    body = {"address": "someone@outlook.com", "name": "P"}
    personal = ok(await mc.post(A, headers=w["h"], json=body), 201)
    assert (
        await mc.post(f"{A}/{personal['id']}/microsoft/connect", headers=w["h"])
    ).status_code == 422
    other = await address(mc, w, "support")  # its domain is not on Microsoft
    r = await mc.post(f"{A}/{other['id']}/microsoft/connect", headers=w["h"])
    assert r.status_code == 422
    missing = await mc.post(f"{A}/{UUID(int=1)}/microsoft/connect", headers=w["h"])
    assert missing.status_code == 404
    assert (
        await mc.post(f"{A}/{other['id']}/microsoft/connect", headers=w["agent"])
    ).status_code == 403


async def test_one_company_belongs_to_one_workspace(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    first = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, first)
    assert (await connect_fully(mc, ms, first, support["id"]))["microsoft"] == "connected"

    second = await desk(mc, app_sessionmaker)
    ms.tenants[second["domain"]] = first["tenant"]  # the same company claims another domain
    mine = await address(mc, second, "sales")
    r = await mc.post(f"{A}/{mine['id']}/microsoft/connect", headers=second["h"])
    assert r.status_code == 409 and "another workspace" in r.json()["error"]["message"]
    assert await connections(app_sessionmaker, second["ws"]) == []

    # a second address of the same company in the same workspace is fine
    sales = await address(mc, first, "sales")
    assert (await connect_fully(mc, ms, first, sales["id"]))["microsoft"] == "connected"


async def test_disconnecting_fails_what_was_waiting_and_allows_a_reconnect(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    await connect_fully(mc, ms, w, support["id"])
    t = await email_ticket(mc, w)
    await reply(mc, w["h"], t["id"], "On its way.")
    [queued_mail] = await queued(app_sessionmaker, w["ws"])
    assert queued_mail["via"] == "microsoft"

    assert (await mc.delete(f"{A}/{support['id']}/microsoft", headers=w["h"])).status_code == 204
    [after] = await queued(app_sessionmaker, w["ws"])
    assert after["status"] == "failed" and "disconnected" in after["last_error"]
    detail = ok(await mc.get(f"/api/v1/tickets/{t['id']}", headers=w["h"]))
    assert any("disconnected" in m["body"] for m in detail["messages"] if m["kind"] == "system")
    assert await connections(app_sessionmaker, w["ws"]) == []
    assert ok(await mc.get(A, headers=w["h"]))[0]["microsoft"] is None

    assert (await mc.delete(f"{A}/{support['id']}/microsoft", headers=w["h"])).status_code == 404
    assert (await connect_fully(mc, ms, w, support["id"]))["microsoft"] == "connected"


async def test_deleting_the_address_removes_the_connection_and_its_directory_row(
    mc: AsyncClient, ms: FakeMicrosoft, app_sessionmaker: Sm
) -> None:
    w = await desk(mc, app_sessionmaker)
    support = await start(mc, ms, w)
    await connect_fully(mc, ms, w, support["id"])
    assert (await mc.delete(f"{A}/{support['id']}", headers=w["h"])).status_code == 204
    assert await connections(app_sessionmaker, w["ws"]) == []
    async with workspace_session(app_sessionmaker, w["ws"]) as s:
        left = await s.execute(
            text("SELECT count(*) FROM microsoft_tenant_directory WHERE workspace_id = :ws"),
            {"ws": w["ws"]},
        )
        assert left.scalar_one() == 0
