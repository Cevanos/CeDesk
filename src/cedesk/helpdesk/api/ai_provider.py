"""AI Triage with the business's own AI key (own-key plan). Admin (Manage AI).

- `GET /ai/triage/provider/models`: the providers and models to choose from.
- `GET /ai/triage/provider`: what is saved (never the key: only its last 4 characters).
- `PUT /ai/triage/provider`: choose provider + model and enter the key.
- `DELETE /ai/triage/provider`: forget the key.
- `POST /ai/triage/provider/test`: ask the provider whether the key can use the model.

All 404 when the server turned own keys off (`CEDESK_AI_OWN_KEY=false`).
"""

from typing import Literal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field, SecretStr

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.domain import ai_provider as rules
from cedesk.helpdesk.service import ai_provider

router = APIRouter(tags=["ai triage"])

ProviderName = Literal["bedrock", "openai", "google", "anthropic"]


def own_keys(request: Request) -> ai_provider.OwnKeys | None:
    """The server's own-key setup (None: `CEDESK_AI_OWN_KEY` is off)."""
    found: ai_provider.OwnKeys | None = getattr(request.app.state, "own_keys", None)
    return found


class ModelOut(BaseModel):
    provider: ProviderName
    provider_name: str
    id: str = Field(description="Send this as `model`.")
    name: str


class ModelsOut(BaseModel):
    items: list[ModelOut]


class UsageOut(BaseModel):
    calls: int = Field(description="Triage calls made with the key (counted for the daily limit).")
    failed: int = Field(description="Of those, calls that failed.")
    input_tokens: int = Field(description="As the provider reported them.")
    output_tokens: int


_NO_USAGE = UsageOut(calls=0, failed=0, input_tokens=0, output_tokens=0)


class ProviderOut(BaseModel):
    configured: bool = Field(description="false: no own key saved.")
    readable: bool = Field(
        description="false: the server's secret key changed since the key was saved; enter "
        "it again."
    )
    provider: ProviderName | None
    provider_name: str | None
    model: str | None
    model_name: str | None = Field(description="null: the saved model is no longer offered.")
    region: str | None = Field(description="Amazon Bedrock only.")
    key_hint: str | None = Field(
        description="Last 4 characters of the API key (Bedrock: of the access key ID)."
    )
    daily_limit: int = Field(
        description="At most this many own-key triage calls a day (UTC); then triage waits "
        "for midnight."
    )
    tested_at: str | None
    test_ok: bool | None = Field(description="null: not tested since the last change.")
    test_message: str | None
    updated_by_name: str | None
    updated_at: str | None
    cevanos_connected: bool
    in_use: Literal["cevanos", "own_key", "none"] = Field(
        description="What AI Triage uses: Cevanos when connected, else the own key."
    )
    usage_today: UsageOut = Field(description="Own-key calls today (UTC).")
    usage_30_days: UsageOut = Field(description="Own-key calls in the last 30 days.")


class ProviderIn(BaseModel):
    provider: ProviderName
    model: str = Field(min_length=1, max_length=100, description="An `id` from /models.")
    region: str | None = Field(default=None, max_length=30,
                               description="Amazon Bedrock only, e.g. us-east-1.")  # fmt: skip
    api_key: SecretStr | None = Field(
        default=None,
        description="OpenAI, Gemini, Anthropic. Leave out to keep the saved one "
        "(required the first time and when the provider changes).",
    )
    access_key_id: SecretStr | None = Field(default=None, description="Bedrock: AKIA...")
    secret_access_key: SecretStr | None = Field(default=None, description="Bedrock.")
    daily_limit: int | None = Field(default=None, description="1 to 100000; default 500.")


class TestOut(BaseModel):
    ok: bool
    message: str
    tested_at: str | None


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value is not None else None


def _out(view: ai_provider.ProviderView) -> ProviderOut:
    return ProviderOut(
        configured=view.configured,
        readable=view.readable,
        provider=view.provider,
        provider_name=view.provider_name,
        model=view.model,
        model_name=view.model_name,
        region=view.region,
        key_hint=view.key_hint,
        daily_limit=view.daily_limit,
        tested_at=view.tested_at.isoformat() if view.tested_at else None,
        test_ok=view.test_ok,
        test_message=view.test_message,
        updated_by_name=view.updated_by_name,
        updated_at=view.updated_at.isoformat() if view.updated_at else None,
        cevanos_connected=view.cevanos_connected,
        in_use=view.in_use,
        usage_today=UsageOut(**view.usage_today) if view.usage_today else _NO_USAGE,
        usage_30_days=UsageOut(**view.usage_30_days) if view.usage_30_days else _NO_USAGE,
    )


@router.get("/ai/triage/provider/models", response_model=ModelsOut,
            summary="Providers and models for an own AI key (Admin)")  # fmt: skip
async def list_models(request: Request, caller: CallerDep) -> ModelsOut:
    found = ai_provider.models(caller, own_keys(request))
    return ModelsOut(items=[
        ModelOut(provider=m.provider.value, provider_name=rules.PROVIDER_NAMES[m.provider],
                 id=m.id, name=m.name)
        for m in found
    ])  # fmt: skip


@router.get("/ai/triage/provider", response_model=ProviderOut,
            summary="The own AI key for AI Triage (Admin)")  # fmt: skip
async def get_provider(request: Request, caller: CallerDep, sm: SessionmakerDep) -> ProviderOut:
    return _out(await ai_provider.get(sm, own_keys(request), caller))


@router.put(
    "/ai/triage/provider",
    response_model=ProviderOut,
    summary="Choose the AI provider and model, and enter the key (Admin)",
    description="The key is stored encrypted and never returned.",
)
async def save_provider(
    body: ProviderIn, request: Request, caller: CallerDep, sm: SessionmakerDep
) -> ProviderOut:
    view = await ai_provider.save(
        sm, own_keys(request), caller,
        provider=body.provider, model=body.model, region=body.region,
        credentials={
            "api_key": _secret(body.api_key),
            "access_key_id": _secret(body.access_key_id),
            "secret_access_key": _secret(body.secret_access_key),
        },
        daily_limit=body.daily_limit,
    )  # fmt: skip
    return _out(view)


@router.delete("/ai/triage/provider", status_code=status.HTTP_204_NO_CONTENT,
               summary="Forget the own AI key (Admin)")  # fmt: skip
async def remove_provider(request: Request, caller: CallerDep, sm: SessionmakerDep) -> None:
    await ai_provider.remove(sm, own_keys(request), caller)


@router.post(
    "/ai/triage/provider/test",
    response_model=TestOut,
    summary="Test the saved key with the provider (Admin)",
    description="Asks the provider whether the key can use the model. No ticket text is sent "
    "and nothing is charged. 503 when the provider can't be reached.",
)
async def test_provider(request: Request, caller: CallerDep, sm: SessionmakerDep) -> TestOut:
    found = await ai_provider.test(sm, own_keys(request), caller)
    return TestOut(ok=found.ok, message=found.message,
                   tested_at=found.tested_at.isoformat() if found.tested_at else None)  # fmt: skip
