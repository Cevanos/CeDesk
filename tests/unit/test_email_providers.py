"""Email provider adapters without a network (email provider plan, phases 1 and 2): what an
Admin may enter, SNS signature checks (real RSA signatures), Amazon SES through botocore's
Stubber, SMTP error meanings and the private-address refusal, and the IMAP cursor.

These prove CeDesk's side only. Whether SES or a real SMTP server accepts our email is
the provider contract test's job (run by hand with real accounts)."""

import base64
import smtplib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import boto3
import pytest
from botocore.stub import ANY, Stubber
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from cedesk.email_providers import net, sns
from cedesk.email_providers.base import Opened
from cedesk.email_providers.imap import Cursor, ImapProvider
from cedesk.email_providers.ses import SesProvider, ses_error
from cedesk.helpdesk.domain import email_providers as rules
from cedesk.helpdesk.domain.email_providers import ConfigError, ErrorCode
from cedesk.mail import OutgoingEmail, SendError, smtp_error

# What an Admin enters


def test_smtp_settings_are_checked() -> None:
    ok = rules.smtp_config({"host": "SMTP.Gmail.com.", "port": "587", "username": "a@b.c"},
                           dev=False)  # fmt: skip
    assert ok.config == {"host": "smtp.gmail.com", "port": 587, "security": "starttls",
                         "username": "a@b.c"}  # fmt: skip
    assert ok.needs_secret is True
    assert rules.smtp_config({"host": "smtp.x.io", "port": 465}, dev=False).config["security"] \
        == "ssl"  # fmt: skip
    for bad, says in [
        ({"host": "smtp.office365.com", "port": 587}, "Microsoft 365"),
        ({"host": "outlook.office365.com", "port": 587}, "Microsoft 365"),
        ({"host": "127.0.0.1", "port": 587}, "server's name"),
        ({"host": "http://smtp.x.io", "port": 587}, "server's name"),
        ({"host": "smtp.x.io", "port": 25}, "port"),
        ({"host": "smtp.x.io", "port": "x"}, "number"),
        ({"host": "smtp.x.io", "port": 587, "security": "none"}, "encrypted"),
        ({"host": "smtp.x.io", "port": 587, "username": "a\r\nRCPT"}, "line breaks"),
    ]:
        with pytest.raises(ConfigError, match=says):
            rules.smtp_config(bad, dev=False)
    # A developer's test server.
    dev = rules.smtp_config({"host": "localhost", "port": 1025, "security": "none"}, dev=True)
    assert dev.config["host"] == "localhost" and dev.needs_secret is False


def test_imap_settings_are_checked() -> None:
    found = rules.imap_config({"host": "imap.gmail.com", "username": "a@b.c"}, dev=False)
    assert found == {"host": "imap.gmail.com", "port": 993, "security": "ssl",
                     "username": "a@b.c", "folder": "INBOX"}  # fmt: skip
    with pytest.raises(ConfigError, match="ssl"):
        rules.imap_config({"host": "imap.x.io", "port": 993, "security": "starttls",
                           "username": "a"}, dev=False)  # fmt: skip
    with pytest.raises(ConfigError, match="quotes"):
        rules.imap_config({"host": "imap.x.io", "username": "a", "folder": 'IN"BOX'}, dev=False)


def test_ses_settings_are_checked() -> None:
    role = rules.ses_config(
        {"region": "ap-south-1", "role_arn": "arn:aws:iam::123456789012:role/CeDesk"},
        external_id="cedesk-1",
    )
    assert role.config == {"region": "ap-south-1", "auth": "role",
                           "role_arn": "arn:aws:iam::123456789012:role/CeDesk",
                           "external_id": "cedesk-1", "configuration_set": None}  # fmt: skip
    assert role.needs_secret is False
    keys = rules.ses_config({"region": "eu-west-1", "auth": "keys",
                             "access_key_id": "AKIAABCDEFGHIJKLMNOP"}, external_id="x")  # fmt: skip
    assert keys.needs_secret is True and "external_id" not in keys.config
    with pytest.raises(ConfigError, match="region"):
        rules.ses_config({"region": "xx-1", "role_arn": "x"}, external_id="x")
    with pytest.raises(ConfigError, match="receive"):
        rules.ses_inbound_config({"topic_arn": "arn:aws:sns:ap-south-2:123456789012:t"},
                                 "ap-south-2")  # fmt: skip
    with pytest.raises(ConfigError, match="region"):
        rules.ses_inbound_config({"topic_arn": "arn:aws:sns:us-east-1:123456789012:t"},
                                 "ap-south-1")  # fmt: skip
    assert rules.new_external_id() != rules.new_external_id()


def test_only_a_secret_end_is_shown_and_codes_have_plain_words() -> None:
    assert rules.hint("abcd efgh ijkl mnop") == "mnop"
    assert rules.hint("short") == ""  # too short to show any of it
    for code in ErrorCode:
        assert rules.MESSAGES[code]
    assert rules.message("nonsense") == "The provider couldn't send it."


# SMTP


def test_smtp_errors_keep_their_meaning_and_get_a_code() -> None:
    auth = smtp_error(smtplib.SMTPAuthenticationError(535, b"bad"))
    assert auth.permanent and auth.code == "auth_failed"
    refused = smtp_error(smtplib.SMTPRecipientsRefused({"a@b.c": (550, b"no")}))
    assert refused.permanent and refused.code == "recipient_rejected"
    slow = smtp_error(smtplib.SMTPResponseException(454, b"Throttling failure"))
    assert not slow.permanent and slow.code == "rate_limited"
    rejected = smtp_error(smtplib.SMTPResponseException(554, b"Message rejected"))
    assert rejected.permanent
    assert smtp_error(TimeoutError()).code == "timeout"
    assert not smtp_error(ConnectionRefusedError()).permanent
    # Never the server's own words (they may repeat an address).
    assert "Throttling" not in str(slow)


def test_a_mail_server_on_a_private_address_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolves(*found: str) -> Callable[..., Any]:
        return lambda host, port, **kw: [(2, 1, 6, "", (a, port)) for a in found]

    monkeypatch.setattr(net.socket, "getaddrinfo", resolves("10.0.0.5"))
    with pytest.raises(net.Refused, match="public"):
        net.checked_address("smtp.evil.test", 587, allow_private=False)
    monkeypatch.setattr(net.socket, "getaddrinfo", resolves("8.8.8.8", "169.254.169.254"))
    with pytest.raises(net.Refused):  # any private answer: refused (DNS rebinding)
        net.checked_address("smtp.evil.test", 587, allow_private=False)
    monkeypatch.setattr(net.socket, "getaddrinfo", resolves("2001:4860::1", "8.8.4.4"))
    assert net.checked_address("smtp.ok.test", 587, allow_private=False) == "8.8.4.4"
    monkeypatch.setattr(net.socket, "getaddrinfo", resolves("127.0.0.1"))
    assert net.checked_address("localhost", 1025, allow_private=True) == "127.0.0.1"


# Amazon SES (botocore's Stubber: the real request shapes, no network)


def opened(**config: Any) -> Opened:
    return Opened(id=uuid4(), workspace_id=uuid4(), kind="ses",
                  config={"region": "ap-south-1", "auth": "keys",
                          "access_key_id": "AKIAABCDEFGHIJKLMNOP", **config},
                  secret="s" * 40)  # fmt: skip


class Stubbed:
    """A boto3 session whose clients answer from Stubbers."""

    def __init__(self) -> None:
        self.clients: dict[str, Any] = {}
        self.stubs: dict[str, Stubber] = {}
        self.made: list[dict[str, Any]] = []

    def stub(self, name: str) -> Stubber:
        if name not in self.stubs:
            client = boto3.client(name, region_name="ap-south-1", aws_access_key_id="k",
                                  aws_secret_access_key="s")  # fmt: skip
            self.clients[name], self.stubs[name] = client, Stubber(client)
            self.stubs[name].activate()
        return self.stubs[name]

    def __call__(self, **kwargs: Any) -> "Stubbed":
        self.made.append(kwargs)
        return self

    def client(self, name: str, config: Any = None) -> Any:
        self.stub(name)
        return self.clients[name]


EMAIL = OutgoingEmail(from_address="support@acme.test", from_name="Acme",
                      to=["priya@example.com"], cc=["ravi@example.com"], subject="Hello",
                      text="Hi", message_id="<abc@acme.test>")  # fmt: skip


async def test_ses_sends_the_raw_email_and_returns_the_ids_recipients_see() -> None:
    boto = Stubbed()
    boto.stub("sesv2").add_response(
        "send_email", {"MessageId": "0109-abc"},
        {"Destination": {"ToAddresses": ["priya@example.com"],
                         "CcAddresses": ["ravi@example.com"]},
         "Content": {"Raw": {"Data": ANY}},
         "ConfigurationSetName": "cedesk"},
    )  # fmt: skip
    ses = SesProvider(opened(configuration_set="cedesk"), session_factory=boto)
    receipt = await ses.send(EMAIL)
    assert receipt is not None and receipt.provider_message_id == "0109-abc"
    assert receipt.delivered_message_ids == ("<0109-abc@email.amazonses.com>",
                                             "<0109-abc@ap-south-1.amazonses.com>")  # fmt: skip
    boto.stubs["sesv2"].assert_no_pending_responses()
    assert boto.made[0]["aws_secret_access_key"] == "s" * 40


@pytest.mark.parametrize(
    ("code", "message", "want", "permanent"),
    [
        ("AccountSuspendedException", "", "account_paused", True),
        ("SendingPausedException", "", "account_paused", True),
        # Never tested (sandbox unknown) and SES didn't name our sender: read as the sandbox.
        ("MessageRejected", "Email address is not verified.", "sandbox", True),
        ("MailFromDomainNotVerifiedException", "", "sender_not_verified", True),
        ("TooManyRequestsException", "Maximum sending rate exceeded.", "rate_limited", False),
        ("LimitExceededException", "", "quota_exceeded", False),
        ("InvalidClientTokenId", "", "auth_failed", True),
        ("NotFoundException", "", "config_invalid", True),
        ("InternalFailure", "", "provider_unavailable", False),
    ],
)  # fmt: skip
async def test_ses_errors_get_a_code(code: str, message: str, want: str, permanent: bool) -> None:
    boto = Stubbed()
    status = 500 if code == "InternalFailure" else 400
    boto.stub("sesv2").add_client_error(
        "send_email", service_error_code=code, service_message=message, http_status_code=status
    )
    with pytest.raises(SendError) as caught:
        await SesProvider(opened(), session_factory=boto).send(EMAIL)
    assert caught.value.code == want and caught.value.permanent is permanent
    assert message == "" or message not in str(caught.value)


@pytest.mark.parametrize(
    ("sandbox", "listed", "want"),
    [
        (True, "priya@example.com", "sandbox"),  # the recipient: about this email only
        (None, "priya@example.com", "sandbox"),  # never tested: read it the same way
        (True, "support@acme.test, priya@example.com", "sender_not_verified"),
        (False, "priya@example.com", "sender_not_verified"),  # production: no recipient rule
    ],
)  # fmt: skip
async def test_not_verified_in_the_sandbox_is_about_the_recipient(
    sandbox: bool | None, listed: str, want: str
) -> None:
    boto = Stubbed()
    text = ("Email address is not verified. The following identities failed the check in "
            f"region AP-SOUTH-1: {listed}")  # fmt: skip
    boto.stub("sesv2").add_client_error("send_email", service_error_code="MessageRejected",
                                        service_message=text)  # fmt: skip
    o = opened()
    o = Opened(o.id, o.workspace_id, o.kind, o.config, o.secret,
               capabilities={} if sandbox is None else {"sandbox": sandbox})  # fmt: skip
    with pytest.raises(SendError) as caught:
        await SesProvider(o, session_factory=boto).send(EMAIL)
    assert caught.value.code == want and caught.value.permanent
    assert (want == "sandbox") is (ErrorCode(want) not in rules.BREAKS_PROVIDER)


def test_the_recipient_hash_needs_the_key() -> None:
    one = rules.recipient_hash(" Priya@Example.com", b"k1")
    assert one == rules.recipient_hash("priya@example.com", b"k1")
    assert one != rules.recipient_hash("priya@example.com", b"k2")
    import hashlib

    assert one != hashlib.sha256(b"priya@example.com").hexdigest()


def test_a_throttled_ses_asks_to_wait() -> None:
    from botocore.exceptions import ClientError

    error = ses_error(ClientError({"Error": {"Code": "TooManyRequestsException",
                                             "Message": "Daily message quota exceeded."}},
                                  "SendEmail"))  # fmt: skip
    assert error.code == "quota_exceeded" and error.retry_after == 3600


ACCOUNT = {
    "ProductionAccessEnabled": False,
    "SendingEnabled": True,
    "EnforcementStatus": "HEALTHY",
    "SendQuota": {"Max24HourSend": 200.0, "MaxSendRate": 1.0, "SentLast24Hours": 3.0},
}
IDENTITY = {"IdentityType": "DOMAIN", "VerifiedForSendingStatus": True,
            "DkimAttributes": {"Status": "SUCCESS"},
            "MailFromAttributes": {"MailFromDomain": "", "MailFromDomainStatus": "PENDING",
                                   "BehaviorOnMxFailure": "USE_DEFAULT_VALUE"}}  # fmt: skip


async def test_the_ses_test_reads_sandbox_quota_and_domains() -> None:
    boto = Stubbed()
    stub = boto.stub("sesv2")
    stub.add_response("get_account", ACCOUNT, {})
    stub.add_response("get_email_identity", IDENTITY, {"EmailIdentity": "acme.test"})
    stub.add_client_error("get_email_identity", service_error_code="NotFoundException",
                          expected_params={"EmailIdentity": "other.test"})  # fmt: skip
    found = await SesProvider(opened(), session_factory=boto).test(("acme.test", "other.test"))
    assert found.ok is False and found.code == ErrorCode.sender_not_verified
    caps = found.capabilities
    assert caps["sandbox"] is True and caps["max_24_hour_send"] == 200.0
    assert caps["identities"]["acme.test"] == {"verified": True, "dkim": "SUCCESS",
                                               "mail_from": "PENDING"}  # fmt: skip
    assert caps["identities"]["other.test"]["verified"] is False


async def test_a_role_that_works_without_the_external_id_is_refused() -> None:
    boto = Stubbed()
    creds = {"Credentials": {"AccessKeyId": "ASIAAAAAAAAAAAAAAAAA", "SecretAccessKey": "x",
                             "SessionToken": "t",
                             "Expiration": datetime.now(UTC) + timedelta(hours=1)}}  # fmt: skip
    role = "arn:aws:iam::123456789012:role/CeDesk"
    sts = boto.stub("sts")
    with_id = {"RoleArn": role, "RoleSessionName": ANY, "DurationSeconds": 900,
               "ExternalId": "cedesk-x"}  # fmt: skip
    without = {k: v for k, v in with_id.items() if k != "ExternalId"}
    sts.add_response("assume_role", creds, with_id)
    boto.stub("sesv2").add_response("get_account", {**ACCOUNT, "ProductionAccessEnabled": True})
    sts.add_response("assume_role", creds, without)  # works without our id: must be refused
    ses = SesProvider(opened(auth="role", role_arn=role, external_id="cedesk-x"),
                      session_factory=boto)  # fmt: skip
    found = await ses.test(())
    assert found.ok is False and found.code == ErrorCode.config_invalid
    assert found.capabilities["external_id_required"] is False

    boto = Stubbed()
    sts = boto.stub("sts")
    sts.add_response("assume_role", creds)
    boto.stub("sesv2").add_response("get_account", {**ACCOUNT, "ProductionAccessEnabled": True})
    sts.add_client_error("assume_role", service_error_code="AccessDenied")
    ses = SesProvider(opened(auth="role", role_arn=role, external_id="cedesk-x"),
                      session_factory=boto)  # fmt: skip
    found = await ses.test(())
    assert found.ok is True and found.capabilities["external_id_required"] is True


# Amazon SNS signatures (real RSA, a self-made certificate)


@pytest.fixture(scope="module")
def signer() -> tuple[rsa.RSAPrivateKey, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sns.amazonaws.com")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1).not_valid_before(now)
            .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))  # fmt: skip
    return key, cert.public_bytes(serialization.Encoding.PEM)


TOPIC = "arn:aws:sns:ap-south-1:123456789012:cedesk-in"
CERT_URL = "https://sns.ap-south-1.amazonaws.com/SimpleNotificationService-abc.pem"


def signed(key: rsa.RSAPrivateKey, version: str = "2", **changes: Any) -> dict[str, Any]:
    message: dict[str, Any] = {
        "Type": "Notification", "MessageId": str(uuid4()), "TopicArn": TOPIC,
        "Subject": "Amazon SES Email Receipt Notification", "Message": '{"a": 1}',
        "Timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "SignatureVersion": version, "SigningCertURL": CERT_URL,
    }  # fmt: skip
    algorithm = hashes.SHA256() if version == "2" else hashes.SHA1()  # noqa: S303
    signature = key.sign(sns.string_to_sign(message), padding.PKCS1v15(), algorithm)
    message["Signature"] = base64.b64encode(signature).decode()
    message.update(changes)
    return message


async def test_a_genuine_sns_message_is_believed(signer: tuple[rsa.RSAPrivateKey, bytes]) -> None:
    key, pem = signer
    fetched: list[str] = []

    async def fetch(url: str) -> bytes:
        fetched.append(url)
        return pem

    verifier = sns.Verifier(fetch)
    await verifier.verify(signed(key, "2"), topics={TOPIC})
    await verifier.verify(signed(key, "1"), topics={TOPIC})
    assert fetched == [CERT_URL]  # the certificate is kept


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"Message": '{"a": 2}'}, "signature"),
        ({"TopicArn": "arn:aws:sns:ap-south-1:123456789012:other"}, "topic"),
        ({"SigningCertURL": "https://evil.test/cert.pem"}, "certificate URL"),
        ({"SigningCertURL": "https://sns.us-east-1.amazonaws.com/x.pem"}, "certificate URL"),
        ({"SigningCertURL": "http://sns.ap-south-1.amazonaws.com/x.pem"}, "certificate URL"),
        ({"SignatureVersion": "3"}, "version"),
        ({"Timestamp": "2020-01-01T00:00:00.000Z"}, "old"),
    ],
)  # fmt: skip
async def test_anything_else_is_refused(
    signer: tuple[rsa.RSAPrivateKey, bytes], changes: dict[str, Any], why: str
) -> None:
    key, pem = signer

    async def fetch(url: str) -> bytes:
        assert url == CERT_URL, "a certificate from anywhere else is never fetched"
        return pem

    with pytest.raises(sns.Rejected, match=why):
        await sns.Verifier(fetch).verify(signed(key, **changes), topics={TOPIC})


def test_only_sns_own_subscribe_link_is_followed() -> None:
    ok = {"TopicArn": TOPIC, "SubscribeURL":
          "https://sns.ap-south-1.amazonaws.com/?Action=ConfirmSubscription&Token=x"}  # fmt: skip
    assert sns.subscribe_url(ok).startswith("https://sns.ap-south-1")
    with pytest.raises(sns.Rejected):
        sns.subscribe_url({**ok, "SubscribeURL": "https://169.254.169.254/?Action=x"})
    with pytest.raises(sns.Rejected):
        sns.parse(b'{"Type": "Something"}')


# IMAP: where it got to


class FakeBox:
    def __init__(self, validity: int, uid_next: int, messages: dict[int, bytes]) -> None:
        self.validity, self.uid_next, self.messages = validity, uid_next, messages
        self.fetched: list[str] = []

    def response(self, name: str) -> tuple[str, list[bytes]]:
        value = self.validity if name == "UIDVALIDITY" else self.uid_next
        return name, [str(value).encode()]

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        if command == "SEARCH":
            start = int(args[0].split()[1].split(":")[0])
            found = [u for u in sorted(self.messages) if u >= start] or [max(self.messages)]
            return "OK", [" ".join(str(u) for u in found).encode()]
        uid = int(args[0])
        if args[1] == "(RFC822.SIZE)":
            return "OK", [f"1 (UID {uid} RFC822.SIZE {len(self.messages[uid])})".encode()]
        self.fetched.append(args[1])
        return "OK", [(f"1 (UID {uid} BODY[] {{9}}".encode(), self.messages[uid]), b")"]

    def logout(self) -> None:
        pass


def reader(box: FakeBox, monkeypatch: pytest.MonkeyPatch) -> ImapProvider:
    provider = ImapProvider(Opened(id=uuid4(), workspace_id=uuid4(), kind="smtp", config={},
                                   inbound_config={"host": "imap.x.io", "port": 993,
                                                   "security": "ssl", "username": "a"},
                                   inbound_secret="p"))  # fmt: skip
    monkeypatch.setattr(provider, "_open", lambda deadline: box)
    return provider


async def test_imap_starts_where_it_was_connected_and_moves_on_by_uid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    box = FakeBox(7, 11, {9: b"old", 10: b"older"})
    imap = reader(box, monkeypatch)
    first = await imap.fetch(None, 1000)
    assert first.cursor == Cursor(7, 10) and first.emails == []  # history is not read
    box.messages |= {11: b"new one", 12: b"x" * 2000}
    second = await imap.fetch(first.cursor, 1000)
    assert [u for u, _ in second.emails] == [11] and second.skipped == 1
    assert second.cursor == Cursor(7, 12)
    assert box.fetched == ["(BODY.PEEK[])"]  # never marks it read
    third = await imap.fetch(second.cursor, 1000)  # "13:*" still matches 12: ignored
    assert third.emails == [] and third.cursor == Cursor(7, 12)
    box.validity = 8  # the folder was rebuilt: start again from now
    fourth = await imap.fetch(third.cursor, 1000)
    assert fourth.cursor == Cursor(8, 10) and fourth.emails == []
