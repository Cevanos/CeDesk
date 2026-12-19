"""Connecting Help Scout, HubSpot and Zoho Desk with the vendor's sign-in page (remaining
importers plan): the signed state, the consent links, Zoho's data centres, the stored token
shape, renewing tokens (with a rotated refresh token saved at once), the Help Scout connector
in OAuth mode, and the one-account-per-workspace rule. No network, no database."""

import asyncio
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest

from cedesk.helpdesk.domain import import_oauth as rules
from cedesk.helpdesk.domain.imports import SourceError
from cedesk.helpdesk.service.imports import api_accounts, connectors, helpscout, oauth_tokens
from cedesk.helpdesk.service.imports.http import SourceHttp
from cedesk.helpdesk.service.imports.oauth_tokens import OAuthApp, Refresher
from tests.unit.test_import_helpscout import Fake, no_guard

KEY = "k" * 40
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
APP = OAuthApp("cedesk-app", "cedesk-secret")


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# --- the signed state -------------------------------------------------------------------


def test_state_round_trip_carries_who_and_what() -> None:
    ws, member, conn = uuid4(), uuid4(), uuid4()
    token = rules.sign_state(
        KEY, "zoho", workspace_id=ws, member_id=member, now=NOW, connection_id=conn,
        settings={"org_id": "778"},
    )  # fmt: skip
    state = rules.read_state(KEY, token, "zoho", now=NOW + timedelta(minutes=14))
    assert (state.workspace_id, state.member_id, state.connection_id) == (ws, member, conn)
    assert state.settings == {"org_id": "778"} and state.source == "zoho"


def test_state_is_refused_when_expired_forged_or_for_another_source() -> None:
    token = rules.sign_state(KEY, "helpscout", workspace_id=uuid4(), member_id=uuid4(), now=NOW)
    with pytest.raises(rules.BadState) as late:
        rules.read_state(KEY, token, "helpscout", now=NOW + timedelta(minutes=16))
    assert late.value.expired
    with pytest.raises(rules.BadState):
        rules.read_state("other-key" * 5, token, "helpscout", now=NOW)
    with pytest.raises(rules.BadState):
        rules.read_state(KEY, token, "hubspot", now=NOW)  # replayed at another source
    body, mac = token.split(".")
    with pytest.raises(rules.BadState):
        rules.read_state(KEY, body[:-2] + "AA." + mac, "helpscout", now=NOW)
    for bad in (None, "", "no-dot", "a.b.c", "x" * 2000):
        with pytest.raises(rules.BadState):
            rules.read_state(KEY, bad, "helpscout", now=NOW)


def test_only_the_sources_own_short_settings_ride_in_the_state() -> None:
    raw = {"org_id": "12", "include_archived": True, "subdomain": "evil", "token": "x"}
    assert rules.start_settings("zoho", raw) == {"org_id": "12", "include_archived": "true"}
    assert rules.start_settings("helpscout", raw) == {}
    assert rules.start_settings("zoho", {"org_id": "1; DROP"}) == {}
    assert rules.start_settings("zoho", {"org_id": "9" * 65}) == {}


# --- consent links ----------------------------------------------------------------------


def _query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def test_help_scout_link_has_no_redirect_or_scope() -> None:
    url = rules.authorize_url(rules.PROVIDERS["helpscout"], "cid", "https://x/cb", "st")
    assert url.startswith("https://secure.helpscout.net/authentication/authorizeClientApplication?")
    assert _query(url) == {"client_id": "cid", "state": "st"}


def test_hubspot_link_asks_read_only_scopes() -> None:
    q = _query(
        rules.authorize_url(
            rules.PROVIDERS["hubspot"], "cid", "https://x/cb", "st", code_challenge="ch"
        )
    )
    assert q["redirect_uri"] == "https://x/cb" and q["state"] == "st"
    for scope in q["scope"].split() + q["optional_scope"].split():
        assert scope.endswith((".read", "-read")), scope


def test_hubspot_link_carries_a_pkce_challenge_and_the_others_none() -> None:
    q = _query(
        rules.authorize_url(
            rules.PROVIDERS["hubspot"], "cid", "https://x/cb", "st", code_challenge="ch"
        )
    )
    assert (q["code_challenge"], q["code_challenge_method"]) == ("ch", "S256")
    with pytest.raises(ValueError, match="PKCE"):  # never a HubSpot link without it
        rules.authorize_url(rules.PROVIDERS["hubspot"], "cid", "https://x/cb", "st")
    for source in ("helpscout", "zoho"):  # unchanged: they don't ask for it
        url = rules.authorize_url(
            rules.PROVIDERS[source], "cid", "https://x/cb", "st", code_challenge="ch"
        )
        assert "code_challenge" not in _query(url)


def test_pkce_verifier_is_rfc7636_shaped_secret_bound_and_per_round_trip() -> None:
    verifier = rules.pkce_verifier(KEY, "nonce-1")
    assert 43 <= len(verifier) <= 128
    assert set(verifier) <= set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    )
    assert verifier == rules.pkce_verifier(KEY, "nonce-1")  # made again at the callback
    assert verifier != rules.pkce_verifier(KEY, "nonce-2")  # one per consent round trip
    assert verifier != rules.pkce_verifier("another-key", "nonce-1")  # needs the server secret
    assert "nonce-1" not in verifier


def test_pkce_challenge_is_s256_from_rfc7636_appendix_b() -> None:
    # RFC 7636 Appendix B's own example.
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert rules.pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_zoho_link_asks_offline_access_with_consent() -> None:
    url = rules.authorize_url(rules.PROVIDERS["zoho"], "cid", "https://x/cb", "st")
    q = _query(url)
    assert url.startswith("https://accounts.zoho.com/oauth/v2/auth?")
    assert (q["response_type"], q["access_type"], q["prompt"]) == ("code", "offline", "consent")
    assert all(s.endswith(".READ") for s in q["scope"].split(","))


def test_zoho_regions_come_from_location_and_never_from_a_typed_host() -> None:
    assert [rules.zoho_region(x) for x in ("us", "EU", " in ", "au", "jp")] == [
        "us", "eu", "in", "au", "jp"]  # fmt: skip
    for unknown in (None, "", "accounts.evil.com", "xx", "zohocloud.ca"):
        assert rules.zoho_region(unknown) is None and not rules.zoho_unsupported(unknown)


def test_zoho_canada_saudi_uk_and_china_connect() -> None:
    # From Zoho's documented data-centre domains; not yet tried on a live account.
    for location in ("ca", "SA", " uk ", "cn"):
        assert rules.zoho_region(location) == location.strip().lower()
        assert not rules.zoho_unsupported(location)


def test_stored_tokens_have_a_wall_clock_expiry() -> None:
    got = rules.stored("a", "r", 3600, now=1000.0)
    assert got == {"auth": "oauth", "access_token": "a", "refresh_token": "r", "expires_at": "4600"}
    assert rules.stored("a", None, "junk", now=5.0) == {
        "auth": "oauth", "access_token": "a", "expires_at": "5"}  # fmt: skip
    assert rules.is_oauth(got) and not rules.is_oauth({"token": "x"})


# --- renewing tokens --------------------------------------------------------------------


class TokenFake:
    def __init__(self, *, rotate: bool = True, status: int = 200) -> None:
        self.forms: list[dict[str, str]] = []
        self.rotate, self.status, self.n = rotate, status, 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/v2/oauth2/token"
        form = dict(httpx.QueryParams(request.content.decode()))
        self.forms.append(form)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "invalid_grant"})
        self.n += 1
        body: dict[str, Any] = {"access_token": f"new-{self.n}", "expires_in": 172800}
        if self.rotate:
            body["refresh_token"] = f"refresh-{self.n}"
        return httpx.Response(200, json=body)


class Store:
    """The framework's coordinator in miniature: one stored copy of the credentials, one
    renewal at a time, every change recorded in `saved`."""

    def __init__(self, creds: Mapping[str, str], saved: list[Any]) -> None:
        self.stored = dict(creds)
        self.saved = saved
        self.lock = asyncio.Lock()

    async def coordinate(self, renew: oauth_tokens.Renew) -> Mapping[str, str]:
        async with self.lock:
            renewed = dict(await renew(self.stored))
            if renewed != self.stored:
                self.stored = renewed
                self.saved.append(dict(renewed))
            return renewed


def _refresher(
    fake: Any, creds: Mapping[str, str], saved: list[Any], store: Store | None = None
) -> Refresher:
    http = SourceHttp(
        "api.helpscout.net", headers={}, guard=no_guard, transport=httpx.MockTransport(fake)
    )
    store = store or Store(creds, saved)
    return Refresher(
        http, "/v2/oauth2/token", APP, creds, label="Help Scout", coordinate=store.coordinate
    )


def test_a_good_token_is_used_without_a_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth_tokens, "_wall", lambda: 1000.0)
    fake, saved = TokenFake(), list[Any]()
    r = _refresher(fake, rules.stored("a", "r", 3600, now=1000.0), saved)
    assert run(r.token()) == "a" and fake.forms == [] and saved == []


def test_an_expiring_token_is_renewed_and_the_rotated_refresh_token_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(oauth_tokens, "_wall", lambda: 1000.0)
    fake, saved = TokenFake(), list[Any]()
    r = _refresher(fake, rules.stored("a", "r0", 100, now=1000.0), saved)  # inside the margin
    assert run(r.token()) == "new-1"
    assert fake.forms == [{
        "grant_type": "refresh_token", "refresh_token": "r0",
        "client_id": "cedesk-app", "client_secret": "cedesk-secret"}]  # fmt: skip
    assert saved[-1]["refresh_token"] == "refresh-1" and saved[-1]["access_token"] == "new-1"
    assert run(r.token(fresh=True)) == "new-2"  # refused though good: renewed again
    assert fake.forms[-1]["refresh_token"] == "refresh-1"  # the rotated one is used


def test_a_refresh_token_that_is_not_rotated_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth_tokens, "_wall", lambda: 1000.0)
    saved: list[Any] = []
    r = _refresher(TokenFake(rotate=False), rules.stored("a", "keep", 0, now=1000.0), saved)
    run(r.token())
    assert saved[-1]["refresh_token"] == "keep"


def test_a_revoked_connection_says_connect_again_without_secrets() -> None:
    saved: list[Any] = []
    r = _refresher(TokenFake(status=400), rules.stored("a", "r", 0, now=0.0), saved)
    with pytest.raises(SourceError) as err:
        run(r.token())
    assert err.value.permanent and "Connect again" in str(err.value)
    for secret in ("cedesk-secret", "r", "a"):
        assert f"'{secret}'" not in str(err.value) and saved == []


class StrictRotation(TokenFake):
    """A source that accepts each refresh token once (the strictest rotation)."""

    def __init__(self) -> None:
        super().__init__()
        self.live = {"r0"}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        form = dict(httpx.QueryParams(request.content.decode()))
        if form["refresh_token"] not in self.live:
            self.forms.append(form)
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.live = {f"refresh-{self.n + 1}"}
        return super().__call__(request)


def test_two_connectors_renewing_at_once_ask_once_and_both_get_the_new_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(oauth_tokens, "_wall", lambda: 1000.0)
    fake, saved = StrictRotation(), list[Any]()
    stale = rules.stored("a", "r0", 0, now=1000.0)
    store = Store(stale, saved)
    first, second = _refresher(fake, stale, saved, store), _refresher(fake, stale, saved, store)

    async def both() -> list[str]:
        return list(await asyncio.gather(first.token(), second.token()))

    assert run(both()) == ["new-1", "new-1"]
    assert [f["refresh_token"] for f in fake.forms] == ["r0"]  # one renewal, r0 used once
    assert store.stored["refresh_token"] == "refresh-1" and len(saved) == 1


def test_without_coordination_the_second_renewal_would_be_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the coordinator prevents: two connectors each renewing from their own copy."""
    monkeypatch.setattr(oauth_tokens, "_wall", lambda: 1000.0)
    fake = StrictRotation()
    stale = rules.stored("a", "r0", 0, now=1000.0)
    http = SourceHttp(
        "api.helpscout.net", headers={}, guard=no_guard, transport=httpx.MockTransport(fake)
    )
    alone = [Refresher(http, "/v2/oauth2/token", APP, stale, label="Help Scout") for _ in "ab"]
    assert run(alone[0].token()) == "new-1"
    with pytest.raises(SourceError):
        run(alone[1].token())


def test_a_token_refused_though_good_is_renewed_even_if_the_store_has_it() -> None:
    """`fresh`: the stored token is the one just refused, so it is never adopted back."""
    fake, saved = TokenFake(), list[Any]()
    good = rules.stored("refused-one", "r0", 3600, now=time.time())
    r = _refresher(fake, good, saved)
    assert run(r.token(fresh=True)) == "new-1" and len(fake.forms) == 1


def test_no_app_or_no_refresh_token_is_a_clear_permanent_error() -> None:
    http = SourceHttp("api.helpscout.net", headers={}, guard=no_guard)
    for app, creds in (
        (None, rules.stored("a", "r", 0, now=0.0)),
        (APP, rules.stored("a", None, 0, now=0.0)),
    ):
        with pytest.raises(SourceError) as err:
            run(Refresher(http, "/v2/oauth2/token", app, creds, label="Help Scout").token())
        assert err.value.permanent


def test_only_token_paths_may_be_posted() -> None:
    http = SourceHttp("api.hubapi.com", headers={}, guard=no_guard)
    for bad in ("/oauth/2026-03/token/introspect", "/crm/v3/objects/tickets", "/oauth/v1/x"):
        with pytest.raises(ValueError):
            run(http.exchange_token(bad, {}))


# --- Help Scout in OAuth mode -----------------------------------------------------------


class OAuthFake(Fake):
    """The Help Scout fake, with the OAuth refresh grant instead of client credentials."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            self.requests.append(request)
            form = dict(httpx.QueryParams(request.content.decode()))
            assert form["grant_type"] == "refresh_token" and form["client_id"] == "cedesk-app"
            self.tokens += 1
            self.valid = f"tok-{self.tokens}"
            return httpx.Response(
                200, json={"access_token": self.valid, "refresh_token": f"rt-{self.tokens}",
                           "expires_in": 172800},
            )  # fmt: skip
        return super().__call__(request)


def _oauth_connector(fake: Fake, creds: Mapping[str, str]) -> helpscout.HelpScoutConnector:
    return helpscout.make(
        {}, creds, transport=httpx.MockTransport(fake), guard=no_guard, oauth_app=APP
    )


def test_help_scout_oauth_uses_the_stored_token_then_renews_on_401() -> None:
    fake = OAuthFake()
    fake.valid = "stored"
    creds = {**rules.stored("stored", "rt-0", 172800, now=9e9 - 172800), "expires_at": str(10**11)}
    c = _oauth_connector(fake, creds)
    saved: list[Any] = []
    assert c.oauth_refresher is not None
    c.oauth_refresher.set_coordinate(Store(creds, saved).coordinate)
    info = run(c.check())
    assert fake.tokens == 0 and fake.requests[0].headers["authorization"] == "Bearer stored"
    assert info.account_id == "12345"
    fake.expire()
    run(c.check())
    assert fake.tokens == 1 and saved[-1]["refresh_token"] == "rt-1"
    assert fake.requests[-1].headers["authorization"] == "Bearer tok-1"


def test_help_scout_oauth_does_not_renew_for_a_404() -> None:
    fake = OAuthFake()
    fake.valid = "stored"
    c = _oauth_connector(
        fake, {**rules.stored("stored", "rt", 0, now=0), "expires_at": str(10**11)}
    )
    with pytest.raises(SourceError):
        run(c._get("/v2/nothing-here"))
    assert fake.tokens == 0


def test_the_legacy_app_id_and_secret_still_work_and_report_the_account() -> None:
    from tests.unit.test_import_helpscout import connector

    info = run(connector(Fake()).check())
    assert info.account_id == "12345" and info.name == "Help Scout (sam@example.com)"


def test_the_assignee_name_is_kept_for_the_historical_assignee() -> None:
    from tests.unit.test_import_helpscout import connector

    page = run(connector(Fake()).page("tickets", None))
    named = [t for t in page.items if t.assignee_email]
    assert named and named[0].assignee_name == "Sam Agent"


def test_build_connector_takes_oauth_credentials_without_legacy_fields() -> None:
    secret = json.dumps(rules.stored("a", "r", 3600, now=0))
    got = run(connectors.build_connector("helpscout", {}, secret, oauth_apps={"helpscout": APP}))
    assert isinstance(got, helpscout.HelpScoutConnector) and got.oauth_refresher is not None
    with pytest.raises(SourceError) as missing:
        run(connectors.build_connector("helpscout", {}, json.dumps({"auth": "oauth"})))
    assert "Connect again" in str(missing.value)
    with pytest.raises(SourceError):  # a source with no OAuth flow never reads such a secret
        run(connectors.build_connector("freshdesk", {"subdomain": "x"}, secret))


# --- one account per workspace ----------------------------------------------------------


def test_account_ids_are_digits_only() -> None:
    assert api_accounts.clean(12345) == "12345" and api_accounts.clean(" 77 ") == "77"
    for bad in (None, "", "abc", "1 2", "9" * 65, True):
        assert api_accounts.clean(bad) is None


def test_bound_sets_the_account_once_and_never_replaces_it() -> None:
    assert api_accounts.bound("helpscout", {}, "1") == {"source_account": "1"}
    assert api_accounts.bound("helpscout", {"source_account": "1"}, "2") is None
    assert api_accounts.bound("freshdesk", {}, "1") is None
    assert api_accounts.bound("hubspot", {"mode": "export"}, "1") is None
    assert api_accounts.bound("zoho", {}, None) is None


def test_a_second_account_clashes_with_a_clear_message() -> None:
    why = api_accounts.clash("hubspot", "222", ["111", None, "222"])
    assert why is not None and "HubSpot portal 111" in why and "222" in why
    assert api_accounts.clash("hubspot", "111", ["111", None]) is None
    assert api_accounts.clash("hubspot", None, ["111"]) is None


# --- HubSpot in OAuth mode --------------------------------------------------------------


class HubSpotOAuth:
    """The HubSpot fake behind a token check, with the 2026-03 token endpoint."""

    def __init__(self) -> None:
        self.valid = "stored"
        self.n = 0
        self.forms: list[dict[str, str]] = []
        self.forbid: str | None = None  # a path answered 403 (a scope not granted)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        from tests.unit.test_import_hubspot import route

        if request.url.path == "/oauth/2026-03/token":
            form = dict(httpx.QueryParams(request.content.decode()))
            self.forms.append(form)
            self.n += 1
            self.valid = f"hub-{self.n}"
            return httpx.Response(
                200, json={"access_token": self.valid, "refresh_token": "same-rt",
                           "expires_in": 1800, "token_type": "bearer"},
            )  # fmt: skip
        if request.url.host == "api.hubapi.com":
            if request.headers.get("authorization") != f"Bearer {self.valid}":
                return httpx.Response(401, json={"category": "EXPIRED_AUTHENTICATION"})
            if self.forbid and request.url.path == self.forbid:
                return httpx.Response(403, json={"category": "MISSING_SCOPES"})
        return route(request)


def _hub(fake: HubSpotOAuth) -> Any:
    from cedesk.helpdesk.service.imports import hubspot

    creds = {**rules.stored("stored", "rt-0", 0, now=0), "expires_at": str(10**11)}
    return hubspot.make(
        {}, creds, transport=httpx.MockTransport(fake), guard=no_guard,
        oauth_app=OAuthApp("hub-app", "hub-secret"),
    )  # fmt: skip


def test_hubspot_oauth_reports_the_portal_and_renews_once_on_401() -> None:
    fake = HubSpotOAuth()
    c = _hub(fake)
    info = run(c.check())
    assert info.account_id == "1234567" and fake.forms == []
    fake.valid = "rotated-elsewhere"  # the stored token is refused from now on
    assert run(c.check()).account_id == "1234567"
    assert fake.forms == [{
        "grant_type": "refresh_token", "refresh_token": "rt-0",
        "client_id": "hub-app", "client_secret": "hub-secret"}]  # fmt: skip
    assert c.oauth_refresher.credentials["refresh_token"] == "same-rt"


def test_hubspot_oauth_files_send_the_token_only_to_hubspot() -> None:
    """Attachment security in OAuth mode: the bearer token goes to api.hubapi.com only, a
    redirect to storage and a file on any other host get no Authorization header, and an
    address that isn't https on the default port is never asked."""
    fake = HubSpotOAuth()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "api.hubapi.com" and request.url.path == "/files/v3/files/9":
            return httpx.Response(302, headers={"location": "https://cdn.storage.example/f?s=1"})
        if request.url.host != "api.hubapi.com":
            return httpx.Response(200, content=b"stored")
        return fake(request)

    c = hubspot_make(handler)
    http = c._http
    assert run(http.download("https://api.hubapi.com/files/v3/files/9", 1000)) == b"stored"
    assert [r.url.host for r in seen] == ["api.hubapi.com", "cdn.storage.example"]
    assert seen[0].headers["authorization"] == "Bearer stored"
    assert "authorization" not in seen[1].headers
    seen.clear()
    assert run(http.download("https://elsewhere.example/a.png", 1000)) == b"stored"
    assert "authorization" not in seen[0].headers
    seen.clear()
    for bad in ("http://api.hubapi.com/x", "https://api.hubapi.com:8443/x", "file:///etc/passwd"):
        assert run(http.download(bad, 1000)) is None
    assert seen == []


def hubspot_make(handler: Any) -> Any:
    from cedesk.helpdesk.service.imports import hubspot

    creds = {**rules.stored("stored", "rt-0", 0, now=0), "expires_at": str(10**11)}
    return hubspot.make(
        {}, creds, transport=httpx.MockTransport(handler), guard=no_guard,
        oauth_app=OAuthApp("hub-app", "hub-secret"),
    )  # fmt: skip


def test_hubspot_oauth_never_renews_for_a_missing_scope() -> None:
    fake = HubSpotOAuth()
    fake.forbid = "/crm/v3/owners"
    c = _hub(fake)
    with pytest.raises(SourceError) as err:
        run(c._http.get("/crm/v3/owners"))
    assert err.value.status == 403 and fake.forms == []


def test_hubspot_keeps_the_owner_name_for_the_historical_assignee() -> None:
    from tests.unit.test_import_hubspot import tickets

    t101 = tickets()["101"]
    assert (t101.assignee_email, t101.assignee_name) == ("neha@acme.com", "Neha Rao")


def test_hubspot_legacy_token_still_reports_the_portal() -> None:
    from tests.unit.test_import_hubspot import connector

    assert run(connector().check()).account_id == "1234567"


# --- Zoho Desk in OAuth mode ------------------------------------------------------------


def _zoho(handler: Any, creds: Mapping[str, str], app: OAuthApp | None = APP) -> Any:
    from cedesk.helpdesk.service.imports import zoho

    zoho._TOKENS.clear()
    zoho._ORGS.clear()
    return zoho.make(
        {"region": "in"}, creds, transport=httpx.MockTransport(handler), guard=no_guard,
        oauth_app=app,
    )  # fmt: skip


def test_zoho_oauth_uses_the_stored_token_and_cedesks_client() -> None:
    from tests.unit.test_import_zoho import route

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return route(request)

    creds = rules.stored("zat-1", "zrt-1", 3600, now=time.time())
    info = run(_zoho(handler, creds).check())
    assert info.account_id == "6001" and info.name == "Acme Support (desk.zoho.in)"
    assert all(r.method == "GET" for r in seen)  # no token request: the stored one is good
    assert seen[0].headers["authorization"] == "Zoho-oauthtoken zat-1"


def test_zoho_oauth_renews_with_cedesks_client_when_the_token_is_old() -> None:
    from tests.unit.test_import_zoho import route

    forms: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            forms.append(dict(httpx.QueryParams(request.content.decode())))
        return route(request)

    run(_zoho(handler, rules.stored("old", "zrt-1", 0, now=0)).check())
    assert forms == [{
        "grant_type": "refresh_token", "client_id": "cedesk-app",
        "client_secret": "cedesk-secret", "refresh_token": "zrt-1"}]  # fmt: skip


def test_zoho_oauth_refused_says_connect_again_and_no_app_is_clear() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "invalid_code"})

    with pytest.raises(SourceError) as err:
        run(_zoho(refused, rules.stored("old", "zrt-1", 0, now=0)).check())
    assert err.value.permanent and "Connect again" in str(err.value)
    assert "zrt-1" not in str(err.value) and "cedesk-secret" not in str(err.value)
    with pytest.raises(SourceError) as none:
        _zoho(refused, rules.stored("a", "r", 0, now=0), app=None)
    assert "isn't set up on this server" in str(none.value)


def test_zoho_keeps_the_assignee_name() -> None:
    from tests.unit.test_import_zoho import connector

    first = run(connector().page("tickets", None)).items[0]
    assert (first.assignee_email, first.assignee_name) == ("neha@acme.com", "Neha")
