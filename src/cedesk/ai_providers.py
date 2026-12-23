"""The business's own AI provider for AI Triage (own-key plan).

- `ProviderClient.check` ("Test connection", Phase 1) asks the provider whether the key can
  use the chosen model. It reads the model's catalogue entry only (OpenAI, Anthropic and
  Gemini `GET .../models/{id}`; Bedrock `GetInferenceProfile` / `GetFoundationModel`): no
  ticket text is sent and nothing is charged.
- `ProviderClient.complete` (Phase 2) makes one triage call: a system text and one user
  message in, the model's text and token counts out. OpenAI Chat Completions, the Anthropic
  Messages API, Gemini `generateContent` (each over HTTPS with the business's key) and the
  Bedrock Converse API. A failure is a `ProviderError`: `permanent` when retrying won't
  help (bad key, model not allowed, refused, answer cut short), else tried again later.

The provider addresses are fixed here, not settings a workspace can change, so a
workspace can't make the server call an address of its choosing. Nothing here logs the
key, the prompt or the answer.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import boto3
import httpx
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from cedesk.cevanos_client import CevanosError
from cedesk.helpdesk.domain.ai_provider import PROVIDER_NAMES, Provider

OPENAI_URL = "https://api.openai.com/v1/models/{model}"
ANTHROPIC_URL = "https://api.anthropic.com/v1/models/{model}"
ANTHROPIC_VERSION = "2023-06-01"
GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}"
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_BOTO = BotoConfig(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2})
# The triage call: a reasoning model may think before it answers.
OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"
ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
GOOGLE_GENERATE_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
CALL_TIMEOUT = httpx.Timeout(90.0, connect=10.0)
_BOTO_CALL = BotoConfig(connect_timeout=10, read_timeout=90, retries={"max_attempts": 1})
MAX_OUTPUT_TOKENS = {
    Provider.openai: 8192, Provider.anthropic: 8192, Provider.google: 8192,
    Provider.bedrock: 4096,  # some Bedrock models (Nova) allow no more than about 5k
}  # fmt: skip

_BEDROCK_AUTH = {
    "UnrecognizedClientException", "InvalidSignatureException", "InvalidClientTokenId",
    "SignatureDoesNotMatch", "ExpiredTokenException",
}  # fmt: skip
_BEDROCK_DENIED = {"AccessDeniedException", "AccessDenied"}
_BEDROCK_MISSING = {"ResourceNotFoundException", "ValidationException"}
_BEDROCK_BUSY = {"ThrottlingException", "ServiceUnavailableException", "InternalServerException"}
_GEO_PREFIXES = ("us.", "eu.", "apac.", "global.")

BedrockFactory = Callable[..., Any]  # boto3.client(...); tests pass a stub


class ProviderError(CevanosError):
    """An own-key AI call failed. A `CevanosError` so the AI job runner retries it the same
    way (`permanent`: retrying won't help). The message never holds the key or the text."""


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    message: str
    retry: bool = False  # True: the provider couldn't be reached; nothing is wrong with the key


class ProviderClient:
    def __init__(
        self,
        *,
        http: httpx.AsyncClient | None = None,
        bedrock_client: BedrockFactory = boto3.client,
    ) -> None:
        self._http = http
        self._bedrock_client = bedrock_client

    async def check(
        self, provider: Provider, model_id: str, region: str | None, credentials: dict[str, str]
    ) -> ProbeResult:
        if provider is Provider.bedrock:
            assert region is not None
            return await asyncio.to_thread(self._bedrock, model_id, region, credentials)
        return await self._http_check(provider, model_id, credentials["api_key"])

    async def complete(
        self, provider: Provider, model_id: str, region: str | None,
        credentials: dict[str, str], *, system: str, user: str,
    ) -> Completion:  # fmt: skip
        """One call; the model's text (expected to be one JSON object) and token counts."""
        max_tokens = MAX_OUTPUT_TOKENS[provider]
        if provider is Provider.bedrock:
            assert region is not None
            return await asyncio.to_thread(
                self._bedrock_call, model_id, region, credentials, system, user, max_tokens
            )
        key = credentials["api_key"]
        name = PROVIDER_NAMES[provider]
        if provider is Provider.openai:
            url, headers = OPENAI_CHAT_URL, {"Authorization": f"Bearer {key}"}
            body: dict[str, Any] = {
                "model": model_id,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}],
                "response_format": {"type": "json_object"},
                "max_completion_tokens": max_tokens,
            }  # fmt: skip
        elif provider is Provider.anthropic:
            url = ANTHROPIC_MESSAGES_URL
            headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
            body = {"model": model_id, "max_tokens": max_tokens, "system": system,
                    "messages": [{"role": "user", "content": user}]}  # fmt: skip
        else:
            url = GOOGLE_GENERATE_URL.format(model=model_id)
            headers = {"x-goog-api-key": key}
            body = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"responseMimeType": "application/json",
                                     "maxOutputTokens": max_tokens},
            }  # fmt: skip
        try:
            if self._http is not None:
                response = await self._http.post(url, headers=headers, json=body,
                                                 timeout=CALL_TIMEOUT)  # fmt: skip
            else:
                async with httpx.AsyncClient(timeout=CALL_TIMEOUT) as http:
                    response = await http.post(url, headers=headers, json=body)
        except httpx.TimeoutException:
            raise ProviderError(f"{name} took too long to answer.", permanent=False) from None
        except httpx.HTTPError:
            raise ProviderError(f"{name} can't be reached right now.", permanent=False) from None
        _raise_for(provider, response)
        try:
            data = response.json()
        except ValueError:
            raise ProviderError(
                f"{name} sent an answer that isn't JSON.", permanent=False
            ) from None
        if provider is Provider.openai:
            return _openai_text(data)
        if provider is Provider.anthropic:
            return _anthropic_text(data)
        return _google_text(data)

    def _bedrock_call(
        self, model_id: str, region: str, credentials: dict[str, str], system: str, user: str,
        max_tokens: int,
    ) -> Completion:  # fmt: skip
        try:
            client = self._bedrock_client(
                "bedrock-runtime",
                region_name=region,
                aws_access_key_id=credentials["access_key_id"],
                aws_secret_access_key=credentials["secret_access_key"],
                config=_BOTO_CALL,
            )
            answer = client.converse(
                modelId=model_id,
                system=[{"text": system}],
                messages=[{"role": "user", "content": [{"text": user}]}],
                inferenceConfig={"maxTokens": max_tokens},
            )
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in _BEDROCK_BUSY or code == "ModelNotReadyException":
                raise ProviderError("AWS Bedrock is busy right now.", permanent=False) from None
            if code in _BEDROCK_AUTH:
                raise ProviderError("AWS refused the key.", permanent=True, status=401) from None
            if code in _BEDROCK_DENIED:
                raise ProviderError("The AWS key may not use this Bedrock model.",
                                    permanent=True, status=403) from None  # fmt: skip
            raise ProviderError(f"AWS Bedrock answered {code or 'an error'}.",
                                permanent=True) from None  # fmt: skip
        except BotoCoreError:
            raise ProviderError(
                "AWS Bedrock can't be reached right now.", permanent=False
            ) from None
        stop = answer.get("stopReason")
        if stop == "max_tokens":
            raise ProviderError("The answer was cut short (too long).", permanent=True)
        if stop in ("guardrail_intervened", "content_filtered"):
            raise ProviderError("AWS Bedrock refused to answer.", permanent=True)
        blocks = (answer.get("output") or {}).get("message", {}).get("content") or []
        text = "".join(
            b["text"] for b in blocks if isinstance(b, dict) and isinstance(b.get("text"), str)
        )
        usage = answer.get("usage") or {}
        return Completion(text, _int(usage.get("inputTokens")), _int(usage.get("outputTokens")))

    async def _http_check(self, provider: Provider, model_id: str, key: str) -> ProbeResult:
        if provider is Provider.openai:
            url, headers = OPENAI_URL, {"Authorization": f"Bearer {key}"}
        elif provider is Provider.anthropic:
            url, headers = ANTHROPIC_URL, {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
        else:
            url, headers = GOOGLE_URL, {"x-goog-api-key": key}
        name = PROVIDER_NAMES[provider]
        try:
            if self._http is not None:
                response = await self._http.get(url.format(model=model_id), headers=headers)
            else:
                async with httpx.AsyncClient(timeout=TIMEOUT) as http:
                    response = await http.get(url.format(model=model_id), headers=headers)
        except httpx.HTTPError:
            return ProbeResult(False, f"{name} can't be reached right now. Try again.", retry=True)
        code = response.status_code
        if code == 200:
            return ProbeResult(True, f"The key works and can use {model_id}.")
        if code in (401, 403) or (provider is Provider.google and code == 400):
            return ProbeResult(False, f"{name} refused the key. Check it and enter it again.")
        if code == 404:
            return ProbeResult(
                False, f"The key works, but this account can't use {model_id}. Pick another "
                       "model or enable it with the provider."
            )  # fmt: skip
        if code == 429 or code >= 500:
            return ProbeResult(False, f"{name} is busy right now (HTTP {code}). Try again.",
                               retry=True)  # fmt: skip
        return ProbeResult(False, f"{name} answered HTTP {code}.")

    def _bedrock(self, model_id: str, region: str, credentials: dict[str, str]) -> ProbeResult:
        try:
            client = self._bedrock_client(
                "bedrock",
                region_name=region,
                aws_access_key_id=credentials["access_key_id"],
                aws_secret_access_key=credentials["secret_access_key"],
                config=_BOTO,
            )
            if model_id.startswith(_GEO_PREFIXES):
                client.get_inference_profile(inferenceProfileIdentifier=model_id)
            else:
                client.get_foundation_model(modelIdentifier=model_id)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in _BEDROCK_AUTH:
                return ProbeResult(
                    False, "AWS refused the key. Check the access key ID and secret."
                )
            if code in _BEDROCK_DENIED:
                return ProbeResult(
                    False, "The key works, but it isn't allowed to use Bedrock models. Give the "
                           "IAM user bedrock:InvokeModel and bedrock:Get* permissions."
                )  # fmt: skip
            if code in _BEDROCK_MISSING:
                return ProbeResult(
                    False, f"{model_id} isn't available in {region}. Pick another region or "
                           "model, or enable model access in the Bedrock console."
                )  # fmt: skip
            if code in _BEDROCK_BUSY:
                return ProbeResult(False, "AWS is busy right now. Try again.", retry=True)
            return ProbeResult(False, f"AWS answered {code or 'an error'}.")
        except BotoCoreError:
            return ProbeResult(False, "AWS can't be reached right now. Try again.", retry=True)
        return ProbeResult(True, f"The key works and can use {model_id} in {region}.")


def make_provider_client() -> ProviderClient:
    return ProviderClient()


# Reading the answers


def _int(raw: Any) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else None


def _raise_for(provider: Provider, response: httpx.Response) -> None:
    code = response.status_code
    if code == 200:
        return
    name = PROVIDER_NAMES[provider]
    try:
        detail = response.json()
    except ValueError:
        detail = None
    error = detail.get("error") if isinstance(detail, dict) else None
    kind = str(error.get("code") or error.get("type") or "") if isinstance(error, dict) else ""
    if code in (401, 403) or (provider is Provider.google and code == 400 and "API_KEY" in
                              response.text):  # fmt: skip
        raise ProviderError(f"{name} refused the key.", permanent=True, status=401)
    if code == 404:
        raise ProviderError(f"{name} says this account can't use the model.", permanent=True,
                            status=404)  # fmt: skip
    if kind == "insufficient_quota" or code == 402:
        raise ProviderError(f"The {name} account is out of credit.", permanent=True, status=402)
    if code in (408, 429) or code >= 500:
        raise ProviderError(f"{name} is busy right now (HTTP {code}).", permanent=False,
                            status=code)  # fmt: skip
    raise ProviderError(f"{name} refused the request (HTTP {code}).", permanent=True, status=code)


def _openai_text(data: Any) -> Completion:
    choice = (data.get("choices") or [{}])[0] if isinstance(data, dict) else {}
    message = choice.get("message") or {}
    if choice.get("finish_reason") == "length":
        raise ProviderError("The answer was cut short (too long).", permanent=True)
    if message.get("refusal"):
        raise ProviderError("OpenAI refused to answer.", permanent=True)
    usage = data.get("usage") or {}
    return Completion(str(message.get("content") or ""), _int(usage.get("prompt_tokens")),
                      _int(usage.get("completion_tokens")))  # fmt: skip


def _anthropic_text(data: Any) -> Completion:
    if not isinstance(data, dict):
        data = {}
    stop = data.get("stop_reason")
    if stop == "max_tokens":
        raise ProviderError("The answer was cut short (too long).", permanent=True)
    if stop == "refusal":
        raise ProviderError("Anthropic refused to answer.", permanent=True)
    text = "".join(
        str(b.get("text") or "") for b in data.get("content") or []
        if isinstance(b, dict) and b.get("type") == "text"
    )  # fmt: skip
    usage = data.get("usage") or {}
    return Completion(text, _int(usage.get("input_tokens")), _int(usage.get("output_tokens")))


def _google_text(data: Any) -> Completion:
    if not isinstance(data, dict):
        data = {}
    candidate = (data.get("candidates") or [{}])[0]
    reason = candidate.get("finishReason")
    if reason == "MAX_TOKENS":
        raise ProviderError("The answer was cut short (too long).", permanent=True)
    if reason in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION") or (
        not data.get("candidates") and data.get("promptFeedback")
    ):
        raise ProviderError("Google Gemini refused to answer.", permanent=True)
    parts = (candidate.get("content") or {}).get("parts") or []
    text = "".join(
        str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought")
    )
    usage = data.get("usageMetadata") or {}
    out = _int(usage.get("candidatesTokenCount"))
    thoughts = _int(usage.get("thoughtsTokenCount"))
    if out is not None and thoughts is not None:
        out += thoughts  # thinking is billed as output
    return Completion(text, _int(usage.get("promptTokenCount")), out)
