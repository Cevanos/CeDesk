"""Duplicates and merge across languages (AI-native plan Feature 13): translating one
message (stored beside it) and the team's reading language. The duplicate check is on
`possible-duplicates` (api/issues.py)."""

from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from cedesk.helpdesk.api.deps import CallerDep, SessionmakerDep
from cedesk.helpdesk.service import ai_cross_language

router = APIRouter(tags=["ai"])

LANGUAGE = r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$"


class TranslateIn(BaseModel):
    to: str | None = Field(
        default=None, pattern=LANGUAGE, description="Default: the team's language."
    )


class TranslateOut(BaseModel):
    language: str
    text: str = Field(description="The translation; the message's `body` is unchanged.")
    from_: str | None = Field(alias="from", serialization_alias="from",
                              description="The language Cevanos found.")  # fmt: skip
    stored: bool = Field(description="False: it was already in that language; nothing stored.")


@router.post(
    "/messages/{message_id}/translate",
    response_model=TranslateOut,
    response_model_by_alias=True,
    summary="Translate one message (AI), stored beside the original",
    description="Needs `reply` (it spends credits). Locked without Cevanos (409 "
    "`cevanos_not_connected`); the AI gate applies. A stored translation is returned without "
    "a new call. The original is never replaced.",
)
async def translate(
    message_id: UUID,
    body: TranslateIn,
    request: Request,
    caller: CallerDep,
    sm: SessionmakerDep,
) -> TranslateOut:
    found = await ai_cross_language.translate_message(
        sm, request.app.state.cevanos, caller, message_id, body.to
    )
    return TranslateOut.model_validate(
        {
            "language": found.language,
            "text": found.text,
            "from": found.source,
            "stored": found.stored,
        }
    )


class TeamLanguage(BaseModel):
    language: str = Field(pattern=LANGUAGE, description="e.g. en. Merged customer messages "
                          "are translated into it.")  # fmt: skip


@router.get(
    "/ai/team-language",
    response_model=TeamLanguage,
    summary="The language the team reads (default en)",
)
async def get_team_language(caller: CallerDep, sm: SessionmakerDep) -> TeamLanguage:
    return TeamLanguage(language=await ai_cross_language.team_language(sm, caller))


@router.put(
    "/ai/team-language",
    response_model=TeamLanguage,
    summary="Set the language the team reads",
    description="Needs `manage_ai`.",
)
async def put_team_language(
    body: TeamLanguage, caller: CallerDep, sm: SessionmakerDep
) -> TeamLanguage:
    saved = await ai_cross_language.save_team_language(sm, caller, body.language)
    return TeamLanguage(language=saved)
