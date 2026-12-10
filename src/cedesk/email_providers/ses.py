"""Amazon SES through its API (kind `ses`): sending, the connection test, and reading an
inbound email that an SES receipt rule stored in S3.

Credentials, as the Admin chose:
- `role` (AWS's advice for a third party): CeDesk's own AWS credentials (the standard
  chain: environment, instance role, ...) assume the customer's IAM role with this
  provider's external id, for 15 minutes at a time. The test also checks that the role
  can NOT be assumed without the external id, and refuses it if it can (confused deputy).
- `keys`: an IAM user's access key id and secret (sealed in the database).

Sending: SES v2 `SendEmail` with the raw MIME from `cedesk.mail.build`, so our threading
headers and files go as they are. SES replaces the Message-ID; the receipt carries the
ones recipients see (`ses_delivered_ids`) so the answer still threads. boto3 blocks, so
every call runs in a thread.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    NoCredentialsError,
    ReadTimeoutError,
)

from cedesk.email_providers.base import Opened, TestResult
from cedesk.helpdesk.domain.email_providers import ErrorCode, SesAuth, ses_delivered_ids
from cedesk.mail import OutgoingEmail, SendError, SendReceipt, build

MAX_MESSAGE_BYTES = 40 * 1024 * 1024  # SES v2 raw, after encoding (quotas page)
ROLE_SECONDS = 900
_BOTO = BotoConfig(connect_timeout=10, read_timeout=30, retries={"max_attempts": 2})

SessionFactory = Callable[..., Any]  # boto3.Session(**kwargs); tests pass a stubbed one

_AUTH = {
    "AccessDenied", "AccessDeniedException", "InvalidClientTokenId", "SignatureDoesNotMatch",
    "UnrecognizedClientException", "ExpiredToken", "ExpiredTokenException",
    "InvalidAccessKeyId", "AuthFailure",
}  # fmt: skip
_PAUSED = {"AccountSuspendedException", "SendingPausedException"}
_NOT_VERIFIED = {"MailFromDomainNotVerifiedException", "MailFromDomainNotVerified"}
_SLOW = {"TooManyRequestsException", "Throttling", "ThrottlingException"}
_BAD_CONFIG = {"NotFoundException", "ConfigurationSetDoesNotExist", "ValidationError",
               "InvalidParameterValue", "BadRequestException"}  # fmt: skip


def ses_error(exc: Exception) -> SendError:
    """An SES (or STS) failure as a coded `SendError`; never the provider's text."""

    def err(code: ErrorCode, permanent: bool, retry_after: int | None = None) -> SendError:
        return SendError(code.value, permanent=permanent, code=code.value,
                         retry_after=retry_after)  # fmt: skip

    if isinstance(exc, NoCredentialsError):
        return err(ErrorCode.config_invalid, True)  # this server has no AWS credentials
    if isinstance(exc, (ConnectTimeoutError, ReadTimeoutError)):
        return err(ErrorCode.timeout, False)
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        code, text = str(error.get("Code", "")), str(error.get("Message", ""))
        status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0) or 0)
        if code in _AUTH:
            return err(ErrorCode.auth_failed, True)
        if code in _PAUSED:
            return err(ErrorCode.account_paused, True)
        if code in _NOT_VERIFIED or (code == "MessageRejected" and "not verified" in text):
            return err(ErrorCode.sender_not_verified, True)
        if code in _SLOW:
            if "quota" in text.lower():
                return err(ErrorCode.quota_exceeded, False, 3600)
            return err(ErrorCode.rate_limited, False, 60)
        if code == "LimitExceededException":
            return err(ErrorCode.quota_exceeded, False, 3600)
        if code == "MessageRejected":
            return err(ErrorCode.attachment_blocked if "attachment" in text.lower()
                       else ErrorCode.recipient_rejected, True)  # fmt: skip
        if code in _BAD_CONFIG:
            return err(ErrorCode.config_invalid, True)
        if status >= 500 or code in ("InternalFailure", "ServiceUnavailable"):
            return err(ErrorCode.provider_unavailable, False)
        return err(ErrorCode.config_invalid, True)
    if isinstance(exc, BotoCoreError):
        return err(ErrorCode.provider_unavailable, False)
    return err(ErrorCode.provider_unavailable, False)


@dataclass
class _Assumed:
    session: Any
    until: float


class SesProvider:
    def __init__(self, opened: Opened, *, session_factory: SessionFactory = boto3.Session) -> None:
        config: Mapping[str, Any] = opened.config
        self.region = str(config["region"])
        self.auth = SesAuth(str(config["auth"]))
        self.role_arn = str(config.get("role_arn") or "")
        self.external_id = str(config.get("external_id") or "")
        self.access_key_id = str(config.get("access_key_id") or "")
        self.secret = opened.secret or ""
        self.configuration_set = config.get("configuration_set") or None
        # None: not known (never tested); the sandbox changes what "not verified" means.
        self.sandbox: bool | None = opened.capabilities.get("sandbox")
        self.session_name = f"cedesk-{str(opened.workspace_id)[:8]}"
        self._factory = session_factory
        self._assumed: _Assumed | None = None

    # Credentials

    def _assume(self, *, with_external_id: bool) -> Any:
        sts = self._factory(region_name=self.region).client("sts", config=_BOTO)
        args: dict[str, Any] = {"RoleArn": self.role_arn, "RoleSessionName": self.session_name,
                                "DurationSeconds": ROLE_SECONDS}  # fmt: skip
        if with_external_id:
            args["ExternalId"] = self.external_id
        creds = sts.assume_role(**args)["Credentials"]
        return self._factory(
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
            region_name=self.region,
        )

    def _session(self) -> Any:
        if self.auth is SesAuth.keys:
            return self._factory(aws_access_key_id=self.access_key_id,
                                 aws_secret_access_key=self.secret,
                                 region_name=self.region)  # fmt: skip
        now = time.monotonic()
        if self._assumed is None or self._assumed.until <= now:
            self._assumed = _Assumed(self._assume(with_external_id=True),
                                     now + ROLE_SECONDS - 120)  # fmt: skip
        return self._assumed.session

    def _client(self, name: str) -> Any:
        return self._session().client(name, config=_BOTO)

    # Sending

    def _send(self, email: OutgoingEmail) -> SendReceipt:
        data = build(email).as_bytes()
        if len(data) > MAX_MESSAGE_BYTES:
            raise SendError(ErrorCode.too_large.value, permanent=True, code=ErrorCode.too_large)
        args: dict[str, Any] = {
            "Destination": {"ToAddresses": list(email.to), "CcAddresses": list(email.cc)},
            "Content": {"Raw": {"Data": data}},
        }
        if self.configuration_set:
            args["ConfigurationSetName"] = self.configuration_set
        try:
            answer = self._client("sesv2").send_email(**args)
        except Exception as exc:
            raise self._sandboxed(ses_error(exc), exc, email) from exc
        ses_id = str(answer["MessageId"])
        return SendReceipt(ses_id, tuple(ses_delivered_ids(ses_id, self.region)))

    async def send(self, email: OutgoingEmail) -> SendReceipt | None:
        return await asyncio.to_thread(self._send, email)

    def _sandboxed(self, error: SendError, exc: Exception, email: OutgoingEmail) -> SendError:
        """In the SES sandbox an unverified *recipient* is refused with the same "Email
        address is not verified" as an unverified sender. SES lists the addresses that
        failed: unless ours (the sender) is among them, it is about this email only."""
        if error.code != ErrorCode.sender_not_verified or self.sandbox is False:
            return error
        if not isinstance(exc, ClientError):
            return error
        if exc.response.get("Error", {}).get("Code") != "MessageRejected":
            return error  # e.g. MailFromDomainNotVerified: always about the sender
        text = str(exc.response.get("Error", {}).get("Message", "")).lower()
        if email.from_address.lower() in text:
            return error
        return SendError(ErrorCode.sandbox.value, permanent=True, code=ErrorCode.sandbox)

    # The test

    def _test(self, domains: tuple[str, ...]) -> TestResult:
        try:
            sesv2 = self._client("sesv2")
            account = sesv2.get_account()
        except Exception as exc:
            return TestResult(ok=False, code=ErrorCode(ses_error(exc).code or "config_invalid"))
        quota = account.get("SendQuota") or {}
        found: dict[str, Any] = {
            "sandbox": not account.get("ProductionAccessEnabled", False),
            "sending_enabled": bool(account.get("SendingEnabled", False)),
            "enforcement_status": account.get("EnforcementStatus"),
            "max_24_hour_send": quota.get("Max24HourSend"),
            "max_send_rate": quota.get("MaxSendRate"),
            "sent_last_24_hours": quota.get("SentLast24Hours"),
        }
        identities: dict[str, Any] = {}
        for domain in domains[:5]:  # SES allows 1 call/s for these: a few at most
            try:
                identity = sesv2.get_email_identity(EmailIdentity=domain)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") == "NotFoundException":
                    identities[domain] = {"verified": False, "dkim": None}
                    continue
                return TestResult(ok=False, code=ErrorCode(ses_error(exc).code or "config_invalid"),
                                  capabilities=found)  # fmt: skip
            except Exception as exc:
                return TestResult(ok=False, code=ErrorCode(ses_error(exc).code or "config_invalid"),
                                  capabilities=found)  # fmt: skip
            dkim = identity.get("DkimAttributes") or {}
            mail_from = identity.get("MailFromAttributes") or {}
            identities[domain] = {
                "verified": bool(identity.get("VerifiedForSendingStatus", False)),
                "dkim": dkim.get("Status"),
                "mail_from": mail_from.get("MailFromDomainStatus"),
            }
        found["identities"] = identities
        if self.auth is SesAuth.role:
            try:
                self._assume(with_external_id=False)
            except ClientError:
                pass  # as it should be: the role demands our external id
            except Exception as exc:
                return TestResult(ok=False, code=ErrorCode(ses_error(exc).code or "config_invalid"),
                                  capabilities=found)  # fmt: skip
            else:
                found["external_id_required"] = False
                return TestResult(ok=False, code=ErrorCode.config_invalid, capabilities=found)
            found["external_id_required"] = True
        if not found["sending_enabled"] or found["enforcement_status"] == "SHUTDOWN":
            return TestResult(ok=False, code=ErrorCode.account_paused, capabilities=found)
        unverified = [d for d, v in identities.items() if not v["verified"]]
        if unverified:
            return TestResult(ok=False, code=ErrorCode.sender_not_verified, capabilities=found)
        return TestResult(ok=True, capabilities=found)

    async def test(self, domains: tuple[str, ...] = ()) -> TestResult:
        """Reads the account (sandbox, quotas, paused?) and each sender domain's
        verification and DKIM; sends nothing."""
        return await asyncio.to_thread(self._test, domains)

    # Email in (receipt rule: S3 action + SNS notification)

    def _fetch(self, bucket: str, key: str, max_bytes: int) -> bytes | None:
        """The stored email, or None when it is larger than CeDesk accepts."""
        try:
            s3 = self._client("s3")
            head = s3.head_object(Bucket=bucket, Key=key)
            if int(head.get("ContentLength", 0)) > max_bytes:
                return None
            body = s3.get_object(Bucket=bucket, Key=key)["Body"]
            data: bytes = body.read(max_bytes + 1)
        except Exception as exc:
            raise ses_error(exc) from exc
        return None if len(data) > max_bytes else data

    async def fetch(self, bucket: str, key: str, max_bytes: int) -> bytes | None:
        return await asyncio.to_thread(self._fetch, bucket, key, max_bytes)
