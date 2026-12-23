"""AI Triage with the business's own AI key (own-key plan, Phase 1): the providers and
models a workspace may choose, and the checks on what an Admin enters.

The list is the same providers and models Cevanos offers. There is no default model: the
Admin picks one when adding the key. Pure rules, no I/O.
"""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Provider(StrEnum):
    bedrock = "bedrock"
    openai = "openai"
    google = "google"
    anthropic = "anthropic"


PROVIDER_NAMES = {
    Provider.bedrock: "Amazon Bedrock",
    Provider.openai: "OpenAI",
    Provider.google: "Google Gemini",
    Provider.anthropic: "Anthropic",
}


@dataclass(frozen=True)
class Model:
    provider: Provider
    id: str
    name: str


MODELS: tuple[Model, ...] = (
    Model(Provider.bedrock, "us.amazon.nova-2-lite-v1:0", "Nova 2 Lite"),
    Model(Provider.bedrock, "amazon.nova-pro-v1:0", "Nova Pro"),
    Model(Provider.bedrock, "amazon.nova-lite-v1:0", "Nova Lite"),
    Model(Provider.bedrock, "qwen.qwen3-32b-v1:0", "Qwen3 32B"),
    Model(Provider.bedrock, "qwen.qwen3-next-80b-a3b", "Qwen3 Next 80B"),
    Model(Provider.bedrock, "zai.glm-5", "GLM-5"),
    Model(Provider.bedrock, "deepseek.v3.2", "DeepSeek V3.2"),
    Model(Provider.bedrock, "openai.gpt-oss-120b-1:0", "GPT-OSS 120B"),
    Model(Provider.bedrock, "mistral.mistral-large-3-675b-instruct", "Mistral Large 3"),
    Model(Provider.openai, "gpt-6.1-sol", "GPT-6.1 Sol"),
    Model(Provider.openai, "gpt-6-luna", "GPT-6 Luna"),
    Model(Provider.openai, "gpt-5.6-terra", "GPT-5.6 Terra"),
    Model(Provider.openai, "gpt-5.6-luna", "GPT-5.6 Luna"),
    Model(Provider.openai, "gpt-5.4", "GPT-5.4"),
    Model(Provider.openai, "gpt-5.4-mini", "GPT-5.4 Mini"),
    Model(Provider.openai, "gpt-5.4-nano", "GPT-5.4 Nano"),
    Model(Provider.openai, "gpt-5.2", "GPT-5.2"),
    Model(Provider.openai, "gpt-5.1", "GPT-5.1"),
    Model(Provider.google, "gemini-3.8-flash", "Gemini 3.8 Flash"),
    Model(Provider.google, "gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite"),
    Model(Provider.google, "gemini-3.1-pro-preview", "Gemini 3.1 Pro (preview)"),
    Model(Provider.anthropic, "claude-opus-5-5", "Claude Opus 5.5"),
    Model(Provider.anthropic, "claude-sonnet-5-5", "Claude Sonnet 5.5"),
    Model(Provider.anthropic, "claude-haiku-5-5", "Claude Haiku 5.5"),
    Model(Provider.anthropic, "claude-haiku-4-5-20251001", "Claude Haiku 4.5"),
)
_BY_ID = {(m.provider, m.id): m for m in MODELS}

DAILY_LIMIT_DEFAULT = 500
DAILY_LIMIT_MIN, DAILY_LIMIT_MAX = 1, 100_000

# Bedrock model ids that start with a geography are cross-region inference profiles: they
# only work from a region of that geography.
_GEO_PREFIX = {"us.": ("us-",), "eu.": ("eu-",), "apac.": ("ap-",)}

_API_KEY = re.compile(r"^[\x21-\x7e]{20,512}$")
_ACCESS_KEY_ID = re.compile(r"^AKIA[A-Z0-9]{16}$")
_SECRET_ACCESS_KEY = re.compile(r"^[A-Za-z0-9/+=]{40}$")
_REGION = re.compile(r"^[a-z]{2}(-gov)?-[a-z]+-\d{1,2}$")


class BadSetting(ValueError):
    pass


def model(provider: Provider, model_id: str) -> Model:
    found = _BY_ID.get((provider, model_id))
    if found is None:
        raise BadSetting(
            f"Pick one of the {PROVIDER_NAMES[provider]} models in the list "
            f"(GET /ai/triage/provider/models)."
        )
    return found


def check_region(provider: Provider, model_id: str, region: str | None) -> str | None:
    if provider is not Provider.bedrock:
        if region:
            raise BadSetting("Only Amazon Bedrock takes a region.")
        return None
    region = (region or "").strip()
    if not _REGION.match(region):
        raise BadSetting("Amazon Bedrock needs the AWS region, e.g. us-east-1.")
    for prefix, regions in _GEO_PREFIX.items():
        if model_id.startswith(prefix) and not region.startswith(regions):
            raise BadSetting(
                f"This model runs only from a {prefix.rstrip('.').upper()} region "
                f"(e.g. {regions[0]}east-1)."
            )
    return region


def check_credentials(provider: Provider, given: dict[str, str | None]) -> dict[str, str]:
    """The credentials to seal, or BadSetting. Bedrock: an AWS access key id and secret;
    the others: one API key."""
    if provider is Provider.bedrock:
        key_id = (given.get("access_key_id") or "").strip()
        secret = (given.get("secret_access_key") or "").strip()
        if not _ACCESS_KEY_ID.match(key_id):
            raise BadSetting("AWS access key ID: the AKIA... ID of an IAM user's access key.")
        if not _SECRET_ACCESS_KEY.match(secret):
            raise BadSetting("AWS secret access key: the 40-character secret of that key.")
        return {"access_key_id": key_id, "secret_access_key": secret}
    key = (given.get("api_key") or "").strip()
    if not _API_KEY.match(key):
        raise BadSetting(f"{PROVIDER_NAMES[provider]} API key: paste the whole key, no spaces.")
    return {"api_key": key}


def has_credentials(provider: Provider, given: dict[str, str | None]) -> bool:
    names = ("access_key_id", "secret_access_key") if provider is Provider.bedrock else ("api_key",)
    return any(given.get(n) for n in names)


def check_daily_limit(value: int | None) -> int:
    if value is None:
        return DAILY_LIMIT_DEFAULT
    if not DAILY_LIMIT_MIN <= value <= DAILY_LIMIT_MAX:
        raise BadSetting(f"Daily limit: {DAILY_LIMIT_MIN} to {DAILY_LIMIT_MAX} runs.")
    return value


def hint(credentials: dict[str, str]) -> str:
    """The last 4 characters of the key (or of the AWS access key ID): never the secret."""
    shown = credentials.get("access_key_id") or credentials.get("api_key") or ""
    return shown[-4:]


def to_sealable(credentials: dict[str, str]) -> str:
    return json.dumps(credentials, sort_keys=True)


def from_sealed(opened: str) -> dict[str, str]:
    data: Any = json.loads(opened)
    if not isinstance(data, dict):
        raise ValueError("not credentials")
    return {str(k): str(v) for k, v in data.items()}


def bound_to(workspace_id: object) -> str:
    """What the sealed credentials are bound to: a copy moved to another workspace's row
    can't be opened."""
    return f"{workspace_id}:ai_provider"
