"""Connecting a support address to Microsoft 365, without a database or network: which
domains can be connected, the signed state that carries a connect attempt, and reading
Microsoft's identity token and discovery answer."""

import base64
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from cedesk.helpdesk.domain import microsoft as rules

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
TENANT = "11111111-2222-3333-4444-555555555555"
KEY = "k" * 40


@pytest.mark.parametrize(
    ("domain", "ok"),
    [
        ("acme.in", True),
        ("support.acme.co.uk", True),
        ("xn--bcher-kva.example", True),
        ("acme", False),
        ("acme.1", False),
        ("-acme.in", False),
        ("acme..in", False),
        ("ac me.in", False),
        ("acme.in/../x", False),
        ("acme.in?x=1", False),
        ("ACME.IN", False),
        ("a" * 64 + ".in", False),
        ("", False),
    ],
)
def test_which_domains_are_safe_to_put_in_a_microsoft_address(domain: str, ok: bool) -> None:
    assert rules.valid_domain(domain) is ok


def test_personal_mailboxes_cannot_be_connected() -> None:
    assert rules.is_free_mail("outlook.com") and rules.is_free_mail("Gmail.com")
    assert not rules.is_free_mail("acme.in")


def test_domain_of_an_address() -> None:
    assert rules.domain_of("Info@Acme.IN") == "acme.in"


@pytest.mark.parametrize(
    ("issuer", "tenant"),
    [
        (f"https://login.microsoftonline.com/{TENANT}/v2.0", TENANT),
        (f"https://login.microsoftonline.com/{TENANT}/v2.0/", TENANT),
        (f"https://evil.example/{TENANT}/v2.0", None),
        ("https://login.microsoftonline.com/common/v2.0", None),
        (f"http://login.microsoftonline.com/{TENANT}/v2.0", None),
        (None, None),
        (42, None),
    ],
)
def test_the_tenant_comes_out_of_the_discovery_issuer(issuer: object, tenant: str | None) -> None:
    assert rules.tenant_from_issuer(issuer) == tenant


def _ids() -> dict[str, object]:
    return {"workspace_id": uuid4(), "address_id": uuid4(), "member_id": uuid4()}


def test_a_state_round_trips() -> None:
    ids = _ids()
    token, nonce = rules.sign_state(KEY, "consent", now=NOW, **ids)  # type: ignore[arg-type]
    state = rules.read_state(KEY, token, "consent", now=NOW + timedelta(hours=23))
    assert (state.workspace_id, state.address_id, state.member_id) == tuple(ids.values())
    assert state.nonce == nonce and state.kind == "consent"


def test_a_consent_state_lasts_a_day_and_a_sign_in_state_fifteen_minutes() -> None:
    ids = _ids()
    consent, _ = rules.sign_state(KEY, "consent", now=NOW, **ids)  # type: ignore[arg-type]
    sign_in, _ = rules.sign_state(KEY, "sign_in", now=NOW, **ids)  # type: ignore[arg-type]
    rules.read_state(KEY, consent, "consent", now=NOW + timedelta(hours=23, minutes=59))
    with pytest.raises(rules.BadState) as late:
        rules.read_state(KEY, consent, "consent", now=NOW + timedelta(hours=24))
    assert late.value.expired
    rules.read_state(KEY, sign_in, "sign_in", now=NOW + timedelta(minutes=14))
    with pytest.raises(rules.BadState):
        rules.read_state(KEY, sign_in, "sign_in", now=NOW + timedelta(minutes=15))


def test_a_state_of_the_other_kind_or_another_key_is_refused() -> None:
    token, _ = rules.sign_state(KEY, "consent", now=NOW, **_ids())  # type: ignore[arg-type]
    with pytest.raises(rules.BadState):
        rules.read_state(KEY, token, "sign_in", now=NOW)
    with pytest.raises(rules.BadState):
        rules.read_state("o" * 40, token, "consent", now=NOW)


@pytest.mark.parametrize("bad", [None, "", "abc", "a.b", "a.b.c", "x" * 2000])
def test_a_garbage_state_is_refused(bad: str | None) -> None:
    with pytest.raises(rules.BadState):
        rules.read_state(KEY, bad, "consent", now=NOW)


def test_a_changed_state_is_refused() -> None:
    token, _ = rules.sign_state(KEY, "consent", now=NOW, **_ids())  # type: ignore[arg-type]
    body, mac = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload["w"] = str(uuid4())  # another workspace
    forged = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    with pytest.raises(rules.BadState):
        rules.read_state(KEY, f"{forged}.{mac}", "consent", now=NOW)


def _jwt(claims: object) -> str:
    def part(data: object) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part(claims)}.sig"


def test_the_identity_token_gives_company_audience_and_nonce() -> None:
    claims = rules.read_id_token(_jwt({"tid": TENANT, "aud": "app", "nonce": "n1"}))
    assert claims == rules.IdClaims(tenant_id=TENANT, audience="app", nonce="n1")


@pytest.mark.parametrize(
    "token",
    [
        None,
        "not a token",
        "a.b",
        _jwt({"aud": "app", "nonce": "n"}),
        _jwt({"tid": "common", "aud": "app", "nonce": "n"}),
        _jwt({"tid": TENANT, "aud": 1, "nonce": "n"}),
        _jwt(["tid"]),
    ],
)
def test_an_identity_token_that_is_not_shaped_right_is_refused(token: object) -> None:
    assert rules.read_id_token(token) is None
