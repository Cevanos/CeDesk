"""Public routes with no sign-in (md 2B "Public"): the web form channel (C2) and the
help center (P6). The CSAT link routes are in `portal.py`.
"""

import json
import re
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    ValidationError,
    computed_field,
    model_validator,
)

from cedesk.helpdesk.api import multipart
from cedesk.helpdesk.api.deps import (
    FormLimit,
    PublicLimit,
    SessionmakerDep,
    StoreDep,
    VoteLimit,
    client_ip,
)
from cedesk.helpdesk.api.schemas import Body
from cedesk.helpdesk.api.ticket_schemas import FieldDefOut, FieldValue
from cedesk.helpdesk.domain import portal as rules
from cedesk.helpdesk.domain.paging import DEFAULT_LIMIT, MAX_LIMIT
from cedesk.helpdesk.domain.portal import FORM_RECEIVED
from cedesk.helpdesk.service import articles, web_form
from cedesk.helpdesk.service.attachments import IncomingFiles
from cedesk.helpdesk.service.errors import Invalid

router = APIRouter(tags=["public"])


class FormTypeOut(BaseModel):
    id: UUID
    name: str
    fields: list[FieldDefOut]


class FormFilesOut(BaseModel):
    enabled: bool = Field(description="Files can be attached (Settings > Portal).")
    max_files: int
    max_file_bytes: int
    max_total_bytes: int = Field(description="All the files of one message together.")
    allowed_extensions: list[str] = Field(description="Only these file types are taken.")


class FormOut(BaseModel):
    workspace_name: str
    types: list[FormTypeOut] = Field(description="Show a type picker when there are any.")
    files: FormFilesOut


_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")  # NUL, or half of a surrogate pair


class FormIn(Body):
    name: Annotated[str, StringConstraints(max_length=100)] = ""
    email: Annotated[str, StringConstraints(min_length=3, max_length=320)]
    message: Annotated[str, StringConstraints(min_length=1, max_length=50_000)] = Field(
        description="Its first 60 characters become the subject."
    )
    type_id: UUID | None = None
    fields: dict[str, FieldValue] = Field(default={}, max_length=30)
    website: Annotated[str, StringConstraints(max_length=500)] = Field(
        default="",
        description="Honeypot: render it hidden (off-screen, `tabindex=-1`, "
        '`autocomplete="off"`) and always send it empty. Filled in: nothing is made.',
    )

    @model_validator(mode="after")
    def _storable(self) -> "FormIn":
        # The database can't store these characters: refused here rather than a 500.
        sent = [self.name, self.email, self.message, *self.fields, *self.fields.values()]
        if any(isinstance(v, str) and _UNSTORABLE.search(v) for v in sent):
            raise ValueError("Text contains a character that can't be saved.")
        return self


class FormReceivedOut(BaseModel):
    message: str = Field(description="Show this to the customer.")


_NO_FORM: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown workspace, or its web form is off"}
}


@router.get(
    "/public/{workspace}/form",
    response_model=FormOut,
    summary="The web form: ticket types and their fields (no sign-in)",
    responses=_NO_FORM,
)
async def get_form(workspace: str, request: Request, sm: SessionmakerDep) -> FormOut:
    found = await web_form.form(sm, workspace)
    return FormOut(
        workspace_name=found.workspace_name,
        types=[FormTypeOut(id=t["id"], name=t["name"], fields=t["fields"]) for t in found.types],
        files=FormFilesOut(
            enabled=found.files,
            max_files=rules.FILES_PER_MESSAGE,
            max_file_bytes=multipart.file_max(request),
            max_total_bytes=rules.FILES_TOTAL_MAX,
            allowed_extensions=list(rules.PUBLIC_FILE_TYPES),
        ),
    )


@router.post(
    "/public/{workspace}/form",
    response_model=FormReceivedOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send the web form: makes a ticket (no sign-in)",
    description="Channel `web`; rules, auto-assignment and SLA run as for any new "
    "ticket. Agent replies reach the customer by email. No ticket number comes back "
    "(anyone can post here).",
    responses={
        **_NO_FORM,
        422: {"description": "Bad email, empty message, unknown type, or a field wrong"},
        429: {"description": "Too many posts from this IP, or over 5 an hour from this email"},
    },
    dependencies=[FormLimit],
)
async def send_form(workspace: str, body: FormIn, sm: SessionmakerDep) -> FormReceivedOut:
    await web_form.submit(
        sm,
        workspace,
        name=body.name,
        email=body.email,
        message=body.message,
        type_id=body.type_id,
        fields=body.fields,
        honeypot=body.website,
    )
    return FormReceivedOut(message=FORM_RECEIVED)


_FIELDS_MAX = 20_000  # characters of the `fields` JSON in a form with files


def _form_in(sent: dict[str, str]) -> FormIn:
    """The form's text parts, under the same rules as the JSON body."""
    raw: dict[str, Any] = {k: sent[k] for k in ("name", "email", "message", "website") if k in sent}
    if sent.get("type_id"):
        raw["type_id"] = sent["type_id"]
    if fields := sent.get("fields"):
        try:
            if len(fields) > _FIELDS_MAX:
                raise ValueError("too long")
            raw["fields"] = json.loads(fields)
        except (ValueError, RecursionError):
            raise Invalid("`fields` must be a JSON object.") from None
    try:
        return FormIn.model_validate(raw)
    except ValidationError:
        raise Invalid("The message or its fields are not valid.") from None


@router.post(
    "/public/{workspace}/form/with-files",
    response_model=FormReceivedOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send the web form with files (no sign-in)",
    description="As `POST /public/{workspace}/form`, as a form (`multipart/form-data`), with "
    "files in `files`. The limits and the allowed types are in `files` of the GET. Nothing "
    "is saved when a file is refused. The workspace also takes at most "
    f"{rules.PUBLIC_FILES_PER_HOUR} files or "
    f"{rules.PUBLIC_BYTES_PER_HOUR // (1024 * 1024)} MB an hour this way. The body must "
    f"arrive within {multipart.PUBLIC_READ_SECONDS} seconds, and after the first "
    f"{multipart.PUBLIC_GRACE_SECONDS} at {multipart.PUBLIC_MIN_BYTES_PER_SECOND // 1024} KB "
    "a second or more on average.",
    openapi_extra={
        "requestBody": multipart.form_body(
            {
                "name": {"type": "string"},
                "email": {"type": "string"},
                "message": {"type": "string"},
                "type_id": {"type": "string", "format": "uuid"},
                "fields": {"type": "string", "description": "A JSON object, by field key."},
                "website": {"type": "string", "description": "Honeypot: send it empty."},
            },
            ["email", "message"],
        )
    },
    responses={
        **_NO_FORM,
        403: {"description": "The workspace doesn't take files on this form"},
        413: {"description": "The form is over the size limit"},
        422: {"description": "Bad email, empty message, or a file or field is not accepted"},
        429: {"description": "Too many posts, uploads or files; see Retry-After"},
    },
    dependencies=[FormLimit],
)
async def send_form_with_files(
    workspace: str, request: Request, sm: SessionmakerDep, store: StoreDep
) -> FormReceivedOut:
    # Before anything of the body is read.
    workspace_id = await web_form.check_files_open(sm, workspace)
    with request.app.state.upload_slots.hold(client_ip(request) or "unknown", workspace_id):
        form = await multipart.read_form(request, seconds=multipart.PUBLIC_READ_SECONDS)
        body = _form_in(form.fields)
        await web_form.submit(
            sm,
            workspace,
            name=body.name,
            email=body.email,
            message=body.message,
            type_id=body.type_id,
            fields=body.fields,
            honeypot=body.website,
            files=IncomingFiles(store, form.files, multipart.file_max(request)),
        )
    return FormReceivedOut(message=FORM_RECEIVED)


# Help center (md P6): published articles only.


class PublicCategoryOut(BaseModel):
    id: UUID
    name: str
    article_count: int = Field(description="Published articles in it.")


class PublicArticleRow(BaseModel):
    id: UUID
    title: str
    category_id: UUID | None
    category_name: str | None
    updated_at: datetime
    locale: str = Field(description="The language this row is in.")
    slug: str | None = Field(description="Cosmetic: the page is `/help/<id>/<slug>`.")


class HelpCenterOut(BaseModel):
    workspace_name: str
    indexable: bool = Field(
        description="True when an Admin allowed search engines to index the help center. "
        "Otherwise serve `noindex`."
    )
    default_locale: str = Field(description="The language the articles are written in.")
    locale: str = Field(description="The language asked for (the default one when none was).")
    categories: list[PublicCategoryOut] = Field(description="Only ones with articles.")
    articles: list[PublicArticleRow] = Field(description="Newest first; with `q`, best first.")
    next_cursor: str | None = Field(description="null with `q` (the best 20 only).")


class Alternate(BaseModel):
    locale: str
    slug: str | None


class PublicArticleOut(PublicArticleRow):
    body: str = Field(description="Markdown. Render it without raw HTML.")
    meta_title: str | None = Field(description="For the title tag; fall back to `title`.")
    meta_description: str | None
    canonical_url: str | None = Field(
        description="An override for this language's page only; null means this page is "
        "its own canonical address."
    )
    alternates: list[Alternate] = Field(
        description="Every language the article is published in, this one included: the "
        "`hreflang` links."
    )
    default_locale: str
    fallback: bool = Field(
        description="True when a language was asked for and the article is shown in another."
    )

    @computed_field(description="Every language it is published in, for a language switcher.")  # type: ignore[prop-decorator]
    @property
    def available_locales(self) -> list[str]:
        return [a.locale for a in self.alternates]


class VoteIn(Body):
    helpful: bool
    visitor: Annotated[str, StringConstraints(min_length=8, max_length=100)] = Field(
        description="A random id the page keeps for this browser (e.g. a UUID in "
        "localStorage). One vote per visitor per article; voting again changes it."
    )
    locale: Annotated[str | None, StringConstraints(max_length=11)] = Field(
        default=None, description="The language of the page voted on."
    )
    reason: Annotated[str | None, StringConstraints(max_length=300)] = Field(
        default=None, description='Why it didn\'t help (only with "helpful": false).'
    )


_NO_CENTER: dict[int | str, dict[str, Any]] = {404: {"description": "Unknown workspace"}}
LOCALE_HELP = (
    "A language code such as `hi` or `pt-br`. Each article is shown in that language when it "
    "has a published translation, else in the base language (`pt`), else in the default one."
)


@router.get(
    "/public/{workspace}/articles",
    response_model=HelpCenterOut,
    summary="The help center: categories, articles, search (no sign-in)",
    responses={**_NO_CENTER, 429: {"description": "Too many requests from this IP"}},
    dependencies=[PublicLimit],
)
async def help_center(
    workspace: str,
    sm: SessionmakerDep,
    q: Annotated[str | None, Query(max_length=200, description="Search words")] = None,
    category_id: UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    locale: Annotated[str | None, Query(max_length=11, description=LOCALE_HELP)] = None,
    visitor: Annotated[
        str | None,
        Query(
            min_length=8,
            max_length=100,
            description="The page's random visitor id (as "
            "for votes). A search that finds nothing is kept with it hashed; never an IP.",
        ),
    ] = None,
) -> HelpCenterOut:
    found = await articles.help_center(
        sm, workspace, q=q, category_id=category_id, cursor=cursor, limit=limit, locale=locale,
        visitor=visitor,
    )  # fmt: skip
    return HelpCenterOut(
        workspace_name=found.workspace_name,
        indexable=found.indexable,
        default_locale=found.default_locale,
        locale=found.locale,
        categories=[PublicCategoryOut.model_validate(dict(c)) for c in found.categories],
        articles=[PublicArticleRow.model_validate(dict(a)) for a in found.page.articles],
        next_cursor=found.page.next_cursor,
    )


@router.get(
    "/public/{workspace}/articles/{article_id}",
    response_model=PublicArticleOut,
    summary="One published article (no sign-in)",
    responses={
        404: {"description": "Unknown workspace, or not a published article"},
        429: {"description": "Too many requests from this IP"},
    },
    dependencies=[PublicLimit],
)
async def public_article(
    workspace: str,
    article_id: UUID,
    sm: SessionmakerDep,
    locale: Annotated[str | None, Query(max_length=11, description=LOCALE_HELP)] = None,
) -> PublicArticleOut:
    found = await articles.public_article(sm, workspace, article_id, locale=locale)
    return PublicArticleOut.model_validate(
        {**dict(found.row), "default_locale": found.default_locale, "fallback": found.fallback}
    )


@router.post(
    "/public/{workspace}/articles/{article_id}/vote",
    status_code=status.HTTP_204_NO_CONTENT,
    summary='"Was this helpful?" (no sign-in)',
    responses={404: {"description": "Not a published article"}, 429: {"description": "Too many"}},
    dependencies=[VoteLimit],
)
async def vote(workspace: str, article_id: UUID, body: VoteIn, sm: SessionmakerDep) -> None:
    await articles.vote(
        sm, workspace, article_id, helpful=body.helpful, visitor=body.visitor, locale=body.locale,
        reason=body.reason,
    )  # fmt: skip


class SitemapEntryOut(BaseModel):
    id: UUID
    locale: str
    slug: str | None
    updated_at: datetime
    alternates: list[Alternate]


class SitemapOut(BaseModel):
    indexable: bool = Field(description="False: the list is empty on purpose.")
    entries: list[SitemapEntryOut] = Field(description="One per published article and language.")
    truncated: bool = Field(description="More than 10,000 articles: only the first are listed.")


@router.get(
    "/public/{workspace}/sitemap",
    response_model=SitemapOut,
    summary="The help center's pages for a sitemap.xml (no sign-in)",
    description="Empty until an Admin makes the help center indexable. Cached for 5 minutes "
    "(`Cache-Control`). The frontend turns it into `sitemap.xml` and `robots.txt`.",
    responses={**_NO_CENTER, 429: {"description": "Too many requests from this IP"}},
    dependencies=[PublicLimit],
)
async def sitemap(workspace: str, sm: SessionmakerDep, response: Response) -> SitemapOut:
    found = await articles.sitemap(sm, workspace)
    response.headers["Cache-Control"] = "public, max-age=300"
    return SitemapOut(
        indexable=found.indexable,
        entries=[SitemapEntryOut.model_validate(vars(e)) for e in found.entries],
        truncated=found.truncated,
    )
