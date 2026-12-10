"""The Microsoft client against a fake Microsoft (no network): discovery, the sign-in code
exchange, the app's own token (cached), reading an inbox, and how Microsoft's refusals become
our error kinds."""

import base64
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from cedesk.mail import MailFile, OutgoingEmail
from cedesk.microsoft_client import (
    GRAPH,
    HttpMicrosoft,
    MessageTooLarge,
    MicrosoftError,
    error_for,
)
from cedesk.settings import Settings

TENANT = "11111111-2222-3333-4444-555555555555"
SINCE = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


def settings() -> Settings:
    return Settings(microsoft_client_id="app-id", microsoft_client_secret=SecretStr("shh"))


def id_token(**claims: Any) -> str:
    def part(data: Any) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    body = {"tid": TENANT, "aud": "app-id", "nonce": "n1", **claims}
    return f"{part({'alg': 'none'})}.{part(body)}.x"


class Fake:
    """Answers by URL and records every request."""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        for part, answer in self.routes.items():
            if part in str(request.url):
                if callable(answer):
                    result: httpx.Response = answer(request)
                    return result
                return httpx.Response(200, json=answer)
        return httpx.Response(404, json={"error": {"code": "ResourceNotFound"}})

    def client(self) -> HttpMicrosoft:
        return HttpMicrosoft(settings(), transport=httpx.MockTransport(self))


TOKEN = {"access_token": "t0k", "expires_in": 3600}


async def test_delta_and_bounded_mime_download() -> None:
    link = f"{GRAPH}/users/support@acme.in/changes"
    fake = Fake(
        {
            "/token": TOKEN,
            "/changes": {
                "value": [{"id": "a/b"}, {"id": "removed", "@removed": {"reason": "deleted"}}],
                "@odata.deltaLink": f"{link}?cursor=2",
            },
            "/$value": lambda r: httpx.Response(200, content=b"some mime"),
        }
    )
    client = fake.client()
    page = await client.delta(TENANT, link)
    assert page.ids == ["a/b"] and page.link.endswith("cursor=2") and not page.more
    assert await client.raw_message(TENANT, "support@acme.in", "a/b", 20) == b"some mime"
    assert b"a%2Fb" in fake.seen[-1].url.raw_path
    with pytest.raises(MessageTooLarge):
        await client.raw_message(TENANT, "support@acme.in", "a/b", 4)


@pytest.mark.parametrize(
    ("failing", "size"), [("/send", 0), ("/createUploadSession", 4 * 1024 * 1024)]
)
async def test_a_failed_send_deletes_its_draft(failing: str, size: int) -> None:
    fake = Fake(
        {
            "/token": TOKEN,
            failing: lambda r: httpx.Response(503, json={"error": {"code": "Busy"}}),
            "/messages": {"id": "draft-id", "internetMessageId": "<graph@acme.in>"},
        }
    )
    mail = OutgoingEmail(
        "support@acme.in",
        "Support",
        ["customer@example.com"],
        "Subject",
        "Body",
        message_id="<ce@acme.in>",
        attachments=[MailFile("file.bin", "application/octet-stream", b"a" * size)] if size else [],
    )
    with pytest.raises(MicrosoftError) as caught:
        await fake.client().send_mime(TENANT, "support@acme.in", mail)
    assert caught.value.kind == "busy"
    assert [r.url.path for r in fake.seen if r.method == "DELETE"] == [
        "/v1.0/users/support@acme.in/messages/draft-id"
    ]


@pytest.mark.parametrize("large", [False, True])
async def test_send_uses_mime_and_keeps_graph_credentials_off_attachment_uploads(
    large: bool,
) -> None:
    upload = "https://outlook.office.com/upload?token=example"
    fake = Fake(
        {
            "/token": TOKEN,
            "/createUploadSession": {"uploadUrl": upload},
            upload: lambda r: httpx.Response(201),
            "/send": lambda r: httpx.Response(202),
            "/messages": {"id": "draft-id", "internetMessageId": "<graph@acme.in>"},
        }
    )
    mail = OutgoingEmail(
        "support@acme.in",
        "Support",
        ["customer@example.com"],
        "Subject",
        "Body",
        message_id="<ce@acme.in>",
        attachments=[MailFile("file.bin", "application/octet-stream", b"a" * (4 * 1024 * 1024))]
        if large
        else [],
    )
    assert await fake.client().send_mime(TENANT, "support@acme.in", mail) == "<graph@acme.in>"
    assert b"Message-ID: <ce@acme.in>" in base64.b64decode(fake.seen[1].content)
    assert fake.seen[-1].url.path.endswith("/draft-id/send")
    uploads = [r for r in fake.seen if r.method == "PUT"]
    assert len(uploads) == (2 if large else 0)
    assert all("authorization" not in r.headers for r in uploads)


async def test_an_upload_url_on_another_host_is_refused_for_good_and_nothing_is_uploaded() -> None:
    fake = Fake(
        {
            "/token": TOKEN,
            "/createUploadSession": {"uploadUrl": "https://evil.example/upload"},
            "/messages": {"id": "draft-id"},
        }
    )
    mail = OutgoingEmail(
        "support@acme.in",
        "Support",
        ["customer@example.com"],
        "Subject",
        "Body",
        message_id="<ce@acme.in>",
        attachments=[MailFile("file.bin", "application/octet-stream", b"a" * (4 * 1024 * 1024))],
    )
    with pytest.raises(MicrosoftError) as caught:
        await fake.client().send_mime(TENANT, "support@acme.in", mail)
    assert caught.value.kind == "permanent"
    assert not [r for r in fake.seen if r.method == "PUT"]
    assert [r.method for r in fake.seen if r.method == "DELETE"] == ["DELETE"]  # draft removed


async def test_discovery_gives_the_company_of_a_domain() -> None:
    fake = Fake(
        {
            "/acme.in/v2.0/.well-known": {
                "issuer": f"https://login.microsoftonline.com/{TENANT}/v2.0"
            }
        }
    )
    assert await fake.client().tenant_for_domain("acme.in") == TENANT


async def test_a_domain_not_on_microsoft_has_no_company() -> None:
    fake = Fake({"/gone.in/": lambda r: httpx.Response(400, json={"error": "invalid_request"})})
    assert await fake.client().tenant_for_domain("gone.in") is None


async def test_an_unsafe_domain_is_never_sent_to_microsoft() -> None:
    fake = Fake({})
    assert await fake.client().tenant_for_domain("acme.in/../x") is None
    assert fake.seen == []


async def test_the_sign_in_code_becomes_the_company_and_nonce() -> None:
    owner = "22222222-3333-4444-5555-666666666666"
    global_admin = "62e90394-69f5-4237-9190-012177145e10"
    fake = Fake(
        {"/organizations/oauth2/v2.0/token": {"id_token": id_token(oid=owner, wids=[global_admin])}}
    )
    claims = await fake.client().exchange_code("code-1", "https://api.test/cb")
    assert (claims.tenant_id, claims.audience, claims.nonce) == (TENANT, "app-id", "n1")
    assert claims.object_id == owner and claims.is_mail_admin()
    body = fake.seen[0].content.decode()
    assert "grant_type=authorization_code" in body and "client_secret=shh" in body


async def test_an_answer_without_an_identity_token_is_refused() -> None:
    fake = Fake({"/organizations/oauth2/v2.0/token": {"access_token": "x"}})
    with pytest.raises(MicrosoftError) as err:
        await fake.client().exchange_code("c", "https://api.test/cb")
    assert err.value.kind == "permanent"


async def test_the_apps_token_is_asked_for_once_per_company() -> None:
    fake = Fake({f"/{TENANT}/oauth2/v2.0/token": TOKEN, "/mailFolders/inbox?": {"id": "x"}})
    ms = fake.client()
    await ms.check_mailbox(TENANT, "info@acme.in")
    await ms.check_mailbox(TENANT, "info@acme.in")
    asked = [r for r in fake.seen if r.url.path.endswith("/token")]
    assert len(asked) == 1
    graph = [r for r in fake.seen if r.url.host == "graph.microsoft.com"]
    assert graph[0].headers["authorization"] == "Bearer t0k"


async def test_a_mailbox_that_says_no_is_an_access_error() -> None:
    fake = Fake(
        {
            f"/{TENANT}/oauth2/v2.0/token": TOKEN,
            "/mailFolders/inbox?": lambda r: httpx.Response(
                403, json={"error": {"code": "ErrorAccessDenied"}}
            ),
        }
    )
    with pytest.raises(MicrosoftError) as err:
        await fake.client().check_mailbox(TENANT, "info@acme.in")
    assert err.value.kind == "access" and "ErrorAccessDenied" in str(err.value)
    assert "info@acme.in" not in str(err.value)  # never an address in an error


@pytest.mark.parametrize("owns_mailbox", [False, True])
async def test_mailbox_owner_proof_uses_the_inbox_identity(owns_mailbox: bool) -> None:
    owner = "22222222-3333-4444-5555-666666666666"
    fake = Fake(
        {
            "/oauth2/v2.0/token": TOKEN,
            "/users/info@acme.in/": {"id": "target-inbox"},
            f"/users/{owner}/": {"id": "target-inbox" if owns_mailbox else "another-inbox"},
        }
    )
    client = fake.client()
    if owns_mailbox:
        await client.check_mailbox(TENANT, "info@acme.in", owner_id=owner)
    else:
        with pytest.raises(MicrosoftError) as exc:
            await client.check_mailbox(TENANT, "info@acme.in", owner_id=owner)
        assert exc.value.kind == "access"


async def test_a_company_id_that_is_not_one_is_refused_before_any_request() -> None:
    fake = Fake({})
    with pytest.raises(MicrosoftError):
        await fake.client().check_mailbox("../common", "info@acme.in")
    assert fake.seen == []


async def test_connection_keeps_the_initial_page_for_the_worker() -> None:
    fake = Fake(
        {
            f"/{TENANT}/oauth2/v2.0/token": TOKEN,
            "graph.microsoft.com": {
                "value": [{"id": "arrived-during-connect"}],
                "@odata.nextLink": f"{GRAPH}/users/info@acme.in/next?page=2",
            },
        }
    )
    link = await fake.client().start_delta(TENANT, "info@acme.in", SINCE)
    [first] = [r for r in fake.seen if r.url.host == "graph.microsoft.com"]
    assert str(first.url).replace("%20", " ") == link
    assert "receivedDateTime ge 2026-11-25T12:00:00Z" in link
    assert first.headers["prefer"] == "odata.maxpagesize=50"


async def test_a_link_to_another_host_is_never_followed() -> None:
    fake = Fake(
        {
            f"/{TENANT}/oauth2/v2.0/token": TOKEN,
            "graph.microsoft.com": {"value": [], "@odata.nextLink": "https://evil.example/steal"},
        }
    )
    with pytest.raises(MicrosoftError):
        await fake.client().start_delta(TENANT, "info@acme.in", SINCE)
    assert all(r.url.host != "evil.example" for r in fake.seen)


def _response(status: int, body: Any = None, **headers: str) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers)


@pytest.mark.parametrize(
    ("response", "token", "kind"),
    [
        (_response(401, {"error": {"code": "InvalidAuthenticationToken"}}), False, "access"),
        (_response(403, {"error": {"code": "ErrorAccessDenied"}}), False, "access"),
        (_response(404, {"error": {"code": "ErrorItemNotFound"}}), False, "access"),
        (_response(429, {}, **{"retry-after": "30"}), False, "busy"),
        (_response(503), False, "busy"),
        (_response(500), False, "temporary"),
        (_response(400, {"error": {"code": "BadRequest"}}), False, "permanent"),
        # the token endpoint: the company has not approved CeDesk, or CeDesk's own secret is wrong
        (
            _response(
                400, {"error": "invalid_grant", "error_description": "AADSTS700016: app not found"}
            ),
            True,
            "access",
        ),
        (
            _response(
                401, {"error": "invalid_client", "error_description": "AADSTS7000215: bad secret"}
            ),
            True,
            "server_config",
        ),
        (
            _response(
                401, {"error": "invalid_client", "error_description": "AADSTS7000222: expired"}
            ),
            True,
            "server_config",
        ),
        (
            _response(400, {"error": "invalid_grant", "error_description": "AADSTS70008: used"}),
            True,
            "permanent",
        ),
    ],
)
def test_microsofts_refusals_become_our_error_kinds(
    response: httpx.Response, token: bool, kind: str
) -> None:
    assert error_for(response, token_endpoint=token).kind == kind


def test_a_busy_answer_keeps_its_retry_after() -> None:
    assert error_for(_response(429, {}, **{"retry-after": "30"})).retry_after == 30
    assert error_for(_response(429, {}, **{"retry-after": "999999"})).retry_after == 3600


def test_the_client_id_and_secret_are_set_together() -> None:
    assert Settings().mail_problems() == []
    only_id = Settings(microsoft_client_id="app-id").mail_problems()
    only_secret = Settings(microsoft_client_secret=SecretStr("shh")).mail_problems()
    assert any("CEDESK_MICROSOFT_CLIENT_ID" in p for p in only_id)
    assert any("CEDESK_MICROSOFT_CLIENT_ID" in p for p in only_secret)
    assert settings().mail_problems() == []
