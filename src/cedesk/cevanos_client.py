"""Calls to Cevanos's public `/v1` API with a workspace's key (md 7.1).

Routes (all but `/v1/me` are what Cevanos still has to add, md 14.19 and section 16):
- `GET  /v1/me`                            check a key
- `GET  /v1/conversations/{id}/messages`  the chat, any channel, oldest first; a message's
  `files` (`[{id, name, mime, size}]`, optional) are the customer's files on it
- `GET  /v1/conversations/{id}/messages/{message_id}/files/{file_id}` one of those files,
  its bytes, with its type in `Content-Type`
- `POST /v1/conversations/{id}/take-over` body `{"operator_name"}`: a person has it now
- `POST /v1/conversations/{id}/reply`     body `{"body", "operator_name"}`
- `POST /v1/conversations/{id}/close`
- `GET  /v1/conversations/{id}`           the chat's contact (AI6, `conversations:read`)
- `POST /v1/summaries`                    `{"text"}` -> `{"summary"}` (AI1, `ai:assist`)
- `POST /v1/rewrite`                      `{"text", "tone"}` -> `{"text"}` (AI2)
- `POST /v1/translate`                    `{"text", "to"}` -> `{"text", "from"}` (AI3)
- `POST /v1/drafts`                       `{"text", "agent_id"}` -> `{"text"}` (AI4); with
  `{"customer_text", "conversation", "language", "candidates", "examples"}` -> `{"text",
  "confidence", "sources"}` (AI-native Feature 2)
- `POST /v1/briefings`                    `{"date", "items"}` -> `{"sentences"}` (Feature 1)
- `POST /v1/rules/compose`                `{"text", "vocabulary"}` -> `{"rule", ...}` (Feature 5)
- `GET  /v1/contacts?email=`              contacts with that email (AI5, `contacts:read`)
- `GET  /v1/contacts/{id}/orders`         and `.../payments`: from its stores (AI5)
- `GET  /v1/analytics/summary?from&to`    the AI numbers (AI7, `analytics:read`)
- `POST /v1/governance/holds/{id}/decision` `{"decision", "note", "decided_by"}` (X7)
- `POST /v1/tickets/triage`               AI Triage contract v1 (`ai:assist`)

Every success is `{"data": ...}`, maybe with `"meta": {"credits_used", "credits_remaining",
"request_id"}` (AI-native plan C2); every refusal `{"error": {"code", "message"}}`; a 402 is
`credits_exhausted` (C5). Writes carry `Idempotency-Key` (the outbox effect's key), so a
retry after a lost answer is not a second reply in the customer's chat. The AI calls
(summaries, rewrite, translate, drafts) carry one too when given (`ai:{action id}`, C3), so
a retried AI call is not charged twice.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from cedesk.crypto import Sealer
from cedesk.settings import Settings
from cedesk.storage.base import ObjectStore

TIMEOUT_SECONDS = 20
AI_TIMEOUT_SECONDS = 45  # a summary or a draft is written by a model while the agent waits
USER_AGENT = "CeDesk/1 (+cevanos connector)"


class CevanosError(Exception):
    """`permanent`: retrying won't help (no such chat, bad key, refused body). Otherwise
    Cevanos is down, slow or rate-limiting, and the call is tried again later."""

    def __init__(
        self,
        message: str,
        *,
        permanent: bool,
        status: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.status = status
        self.retry_after = retry_after  # seconds, on a 429


class CevanosApi(Protocol):
    async def me(self) -> Any: ...

    async def messages(self, conversation_id: str) -> Any: ...

    async def file(
        self, conversation_id: str, message_id: str, file_id: str, *, max_bytes: int
    ) -> tuple[bytes, str | None]:
        """One file a customer sent in the chat: its bytes and its type."""
        ...

    async def take_over(self, conversation_id: str, *, operator_name: str, key: str) -> None: ...

    async def reply(
        self, conversation_id: str, *, body: str, operator_name: str, key: str
    ) -> None: ...

    async def close(self, conversation_id: str, *, key: str) -> None: ...

    async def conversation(self, conversation_id: str) -> Any: ...

    async def summarize(self, *, text: str, key: str | None = None) -> Any: ...

    async def rewrite(self, *, text: str, tone: str, key: str | None = None) -> Any: ...

    async def translate(self, *, text: str, to: str, key: str | None = None) -> Any: ...

    async def draft(self, *, text: str, agent_id: str | None, key: str | None = None) -> Any: ...

    async def draft_ahead(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def briefing(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def compose_rule(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def ask_classify(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def ask_phrase(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def import_map(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def report_summary(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def compare_duplicates(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def knowledge_gaps(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def article_draft(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def handover_insights(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def send_suggestion(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def triage_ticket(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def similar_index(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def similar_tickets(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def similar_refs(self, body: Mapping[str, Any], *, key: str) -> Any: ...

    async def contacts(self, *, email: str) -> Any: ...

    async def orders(self, contact_id: str) -> Any: ...

    async def payments(self, contact_id: str) -> Any: ...

    async def analytics(self, *, start: str, end: str) -> Any: ...

    async def hold_decision(
        self, hold_id: str, *, decision: str, note: str | None, decided_by: str, key: str
    ) -> None: ...


@dataclass(frozen=True)
class Connection:
    base_url: str
    api_key: str


def _error(response: httpx.Response) -> CevanosError:
    try:
        detail = response.json().get("error", {})
        code, message = str(detail.get("code", "")), str(detail.get("message", ""))
    except (ValueError, AttributeError):
        code, message = "", ""
    text = f"Cevanos answered {response.status_code}" + (f" {code}" if code else "")
    if message:
        text += f": {message[:200]}"
    # 408 and 429 and 5xx: try later. Other 4xx (bad key, no such chat, refused): won't work.
    temporary = response.status_code in (408, 429) or response.status_code >= 500
    wait = response.headers.get("retry-after", "")
    return CevanosError(
        text,
        permanent=not temporary,
        status=response.status_code,
        retry_after=min(int(wait), 3600) if wait.isdigit() else None,
    )


class HttpCevanos:
    def __init__(
        self, connection: Connection, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._base = connection.base_url.rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {connection.api_key}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        self._transport = transport

    def _url(self, conversation_id: str, action: str) -> str:
        return f"{self._base}/v1/conversations/{quote(conversation_id, safe='')}/{action}"

    async def _call(
        self,
        method: str,
        url: str,
        *,
        json: Mapping[str, Any] | None = None,
        key: str | None,
        params: Mapping[str, str] | None = None,
        wait_seconds: float = TIMEOUT_SECONDS,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        extra = headers
        headers = dict(self._headers)
        headers.update(extra or {})
        if key is not None:
            headers["Idempotency-Key"] = key
        try:
            async with httpx.AsyncClient(
                timeout=wait_seconds, follow_redirects=False, transport=self._transport
            ) as client:
                response = await client.request(
                    method, url, json=json, params=params, headers=headers
                )
        except httpx.HTTPError as exc:
            raise CevanosError(
                f"Cevanos can't be reached: {type(exc).__name__}", permanent=False
            ) from None
        if response.status_code >= 300:
            raise _error(response)
        try:
            return response.json() if response.content else None
        except ValueError:
            raise CevanosError("Cevanos sent an answer that isn't JSON.", permanent=False) from None

    async def me(self) -> Any:
        return await self._call("GET", f"{self._base}/v1/me", key=None)

    async def messages(self, conversation_id: str) -> Any:
        return await self._call("GET", self._url(conversation_id, "messages"), key=None)

    async def file(
        self, conversation_id: str, message_id: str, file_id: str, *, max_bytes: int
    ) -> tuple[bytes, str | None]:
        """A customer's file from the chat. Larger than `max_bytes`: refused, not read whole."""
        url = self._url(
            conversation_id,
            f"messages/{quote(message_id, safe='')}/files/{quote(file_id, safe='')}",
        )
        headers = {**self._headers, "Accept": "*/*"}
        try:
            async with (
                httpx.AsyncClient(
                    timeout=TIMEOUT_SECONDS, follow_redirects=False, transport=self._transport
                ) as client,
                client.stream("GET", url, headers=headers) as response,
            ):
                if response.status_code >= 300:
                    await response.aread()
                    raise _error(response)
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > max_bytes:
                        raise CevanosError("The file is larger than the limit.", permanent=True)
                mime = response.headers.get("content-type", "").split(";")[0].strip() or None
        except httpx.HTTPError as exc:
            raise CevanosError(
                f"Cevanos can't be reached: {type(exc).__name__}", permanent=False
            ) from None
        return bytes(data), mime

    async def take_over(self, conversation_id: str, *, operator_name: str, key: str) -> None:
        await self._call(
            "POST",
            self._url(conversation_id, "take-over"),
            json={"operator_name": operator_name},
            key=key,
        )

    async def reply(self, conversation_id: str, *, body: str, operator_name: str, key: str) -> None:
        await self._call(
            "POST",
            self._url(conversation_id, "reply"),
            json={"body": body, "operator_name": operator_name},
            key=key,
        )

    async def close(self, conversation_id: str, *, key: str) -> None:
        await self._call("POST", self._url(conversation_id, "close"), json={}, key=key)

    async def conversation(self, conversation_id: str) -> Any:
        url = f"{self._base}/v1/conversations/{quote(conversation_id, safe='')}"
        return await self._call("GET", url, key=None)

    async def _ai(self, path: str, body: Mapping[str, Any], key: str | None) -> Any:
        url = f"{self._base}/v1/{path}"
        return await self._call("POST", url, json=body, key=key, wait_seconds=AI_TIMEOUT_SECONDS)

    async def summarize(self, *, text: str, key: str | None = None) -> Any:
        return await self._ai("summaries", {"text": text}, key)

    async def rewrite(self, *, text: str, tone: str, key: str | None = None) -> Any:
        return await self._ai("rewrite", {"text": text, "tone": tone}, key)

    async def translate(self, *, text: str, to: str, key: str | None = None) -> Any:
        return await self._ai("translate", {"text": text, "to": to}, key)

    async def draft(self, *, text: str, agent_id: str | None, key: str | None = None) -> Any:
        return await self._ai("drafts", {"text": text, "agent_id": agent_id}, key)

    async def draft_ahead(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 2: `{customer_text, conversation, language, candidates, examples}` ->
        `{text, confidence, sources}` (the same route as AI4, with more to go on)."""
        return await self._ai("drafts", body, key)

    async def briefing(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 1: `{date, items}` -> `{sentences: [{item, text}]}`."""
        return await self._ai("briefings", body, key)

    async def compose_rule(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 5: `{text, vocabulary}` -> `{rule, explanation, unsure, confidence}`."""
        return await self._ai("rules/compose", body, key)

    async def ask_classify(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 6: `{text, schema, names, today}` -> `{type, filter, report, change,
        reason}` (an intent; Cevanos never gets ticket or customer data)."""
        return await self._ai("ask/classify", body, key)

    async def ask_phrase(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 6: `{question, numbers}` -> `{text}` (one sentence from CeDesk's numbers)."""
        return await self._ai("ask/phrase", body, key)

    async def import_map(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 8: `{source, groups, tags, fields, cedesk}` (names and types only) ->
        `{groups: [{source_id, team_id, confidence, reason}], tags: [{source, cedesk,
        confidence, reason}], fields: [...]}`."""
        return await self._ai("imports/map", body, key)

    async def report_summary(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 7: `{numbers}` (numbers, team names and topics only) -> `{text,
        suggestion}`."""
        return await self._ai("summaries/report", body, key)

    async def compare_duplicates(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 13: `{a: {subject, text, language}, b: {...}}` (redacted, customer text
        as data) -> `{same_problem, confidence, reason, languages: [a, b]}`."""
        return await self._ai("duplicates/compare", body, key)

    async def knowledge_gaps(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 9: `{tickets: [{id, subject}], searches: [{query, count}], articles: [{id,
        title}]}` (subjects redacted) -> `{gaps: [{title, ticket_ids, searches, confidence,
        draft: {title, body}}]}`."""
        return await self._ai("knowledge/gaps", body, key)

    async def article_draft(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature 9: `{article: {title, body}, helpful, not_helpful, reasons}` -> `{title,
        body, reason}` (a suggested edit, never applied)."""
        return await self._ai("articles/draft", body, key)

    async def handover_insights(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature W1: `{week, groups: [{group, reason, topic, count, examples}]}` (examples
        redacted) -> `{insights: [{group, suggestion, kind, article_title}]}`."""
        return await self._ai("handovers/insights", body, key)

    async def send_suggestion(self, body: Mapping[str, Any], *, key: str) -> Any:
        """Feature W1: a suggestion for a Cevanos Admin (`{source, week, reason, topic, count,
        text, kind, article_title}`) -> `{id}`. The same key gives back the same one; CeDesk
        never changes Cevanos itself."""
        return await self._ai("suggestions", body, key)

    async def triage_ticket(self, body: Mapping[str, Any], *, key: str) -> Any:
        """AI Triage (contract v1, docs/developers/11-ai-triage-contract-v1.md): the ticket,
        the closed lists to answer from and what to predict -> `{data: {intent, category,
        urgency, ...}, meta}`. One call per run; the job's key on every retry, so a retry
        is never charged twice."""
        return await self._call(
            "POST", f"{self._base}/v1/tickets/triage", json=body, key=key,
            wait_seconds=AI_TIMEOUT_SECONDS, headers={"X-Contract-Version": "1"},
        )  # fmt: skip

    async def similar_index(self, body: Mapping[str, Any], *, key: str) -> Any:
        """AI Triage C26: `{index: [{ref, summary, intent, resolved_at}], delete: [ref]}`
        -> `{indexed, deleted}`. Summaries only (D16), never a message."""
        return await self._call("POST", f"{self._base}/v1/tickets/similar/index", json=body,
                                key=key, wait_seconds=AI_TIMEOUT_SECONDS)  # fmt: skip

    async def similar_tickets(self, body: Mapping[str, Any], *, key: str) -> Any:
        """AI Triage C26: `{ref, text, intent, limit}` -> `{similar: [{ref, score}]}`,
        refs of this workspace's own index only."""
        return await self._call("POST", f"{self._base}/v1/tickets/similar", json=body,
                                key=key, wait_seconds=AI_TIMEOUT_SECONDS)  # fmt: skip

    async def similar_refs(self, body: Mapping[str, Any], *, key: str) -> Any:
        """AI Triage C26, the nightly check: `{after, limit}` -> `{refs, next}`: what the
        index holds, page by page, so what CeDesk no longer has is deleted there too."""
        return await self._call("POST", f"{self._base}/v1/tickets/similar/refs", json=body,
                                key=key, wait_seconds=AI_TIMEOUT_SECONDS)  # fmt: skip

    async def contacts(self, *, email: str) -> Any:
        return await self._call("GET", f"{self._base}/v1/contacts", key=None,
                                params={"email": email})  # fmt: skip

    def _contact(self, contact_id: str, what: str) -> str:
        return f"{self._base}/v1/contacts/{quote(contact_id, safe='')}/{what}"

    async def orders(self, contact_id: str) -> Any:
        return await self._call("GET", self._contact(contact_id, "orders"), key=None)

    async def payments(self, contact_id: str) -> Any:
        return await self._call("GET", self._contact(contact_id, "payments"), key=None)

    async def analytics(self, *, start: str, end: str) -> Any:
        return await self._call("GET", f"{self._base}/v1/analytics/summary", key=None,
                                params={"from": start, "to": end})  # fmt: skip

    async def hold_decision(
        self, hold_id: str, *, decision: str, note: str | None, decided_by: str, key: str
    ) -> None:
        url = f"{self._base}/v1/governance/holds/{quote(hold_id, safe='')}/decision"
        body = {"decision": decision, "note": note, "decided_by": decided_by}
        await self._call("POST", url, json=body, key=key)


Connect = Callable[[Connection], CevanosApi]


@dataclass(frozen=True)
class ChatFiles:
    """Where the files customers send in a chat are kept, and the largest one kept."""

    store: ObjectStore
    max_bytes: int


@dataclass(frozen=True)
class Cevanos:
    """The connector for this deployment: Cevanos's address, the sealer for the keys kept
    in the database, and how a key becomes a client (a fake one in tests)."""

    base_url: str
    sealer: Sealer
    connect: Connect
    files: ChatFiles | None = None  # None: a chat's files are not copied to the ticket

    def api(self, api_key: str) -> CevanosApi:
        return self.connect(Connection(self.base_url, api_key))


def make_cevanos(
    settings: Settings, connect: Connect | None = None, *, store: ObjectStore | None = None
) -> Cevanos:
    return Cevanos(
        base_url=settings.cevanos_url.strip().rstrip("/"),
        sealer=Sealer(settings.secret_key.get_secret_value()),
        connect=connect or HttpCevanos,
        files=ChatFiles(store, settings.attachment_max_bytes) if store is not None else None,
    )
