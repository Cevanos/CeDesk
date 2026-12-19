"""Help Scout's `page=N` lists read with an overlap: a record deleted or merged away on a page
already read moves every later record back a place, and none of them is skipped or read
twice (conversations by `number`, customers by `createdAt` and id)."""

import asyncio
from typing import Any

import httpx

from cedesk.helpdesk.service.imports.helpscout import HelpScoutConnector, make

SIZE = 2  # records a page in this fake (Help Scout's own is 50)


async def no_guard(host: str) -> None:
    return None


class Listing:
    """A Help Scout account whose conversation and customer lists change between reads:
    `after_read[n]` runs once page `n` of `path` has been answered."""

    def __init__(self, conversations: int, customers: list[tuple[int, str]]) -> None:
        self.conversations = [
            {"id": 1000 + n, "number": n, "status": "active", "createdAt": "2025-03-01T10:00:00Z",
             "primaryCustomer": {"id": 1, "email": "ann@example.org"}}
            for n in range(1, conversations + 1)
        ]  # fmt: skip
        self.customers = [
            {"id": cid, "firstName": f"C{cid}", "createdAt": at} for cid, at in customers
        ]
        self.after_read: dict[tuple[str, int], Any] = {}
        self.reads: list[tuple[str, int]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 172800})
        if path.endswith("/threads"):
            return httpx.Response(200, json={"_embedded": {"threads": []}, "page": {}})
        rows = {"/v2/conversations": self.conversations, "/v2/customers": self.customers}.get(path)
        if rows is None:
            return httpx.Response(404, json={})
        number = int(request.url.params.get("page", "1"))
        key = "conversations" if path == "/v2/conversations" else "customers"
        pages = max(1, -(-len(rows) // SIZE))
        body = {
            "_embedded": {key: list(rows[(number - 1) * SIZE : number * SIZE])},
            "page": {"size": SIZE, "totalElements": len(rows), "totalPages": pages,
                     "number": number},
        }  # fmt: skip
        self.reads.append((path, number))
        change = self.after_read.pop((path, number), None)
        if change is not None:
            change()
        return httpx.Response(200, json=body)

    def delete(self, path: str, record: int) -> None:
        rows = self.conversations if path == "/v2/conversations" else self.customers
        rows[:] = [r for r in rows if r["id"] != record]


def connector(listing: Listing) -> HelpScoutConnector:
    creds = {"app_id": "app-1", "app_secret": "s"}
    return make({}, creds, transport=httpx.MockTransport(listing), guard=no_guard)


def every(c: HelpScoutConnector, kind: str) -> list[str]:
    async def go() -> list[str]:
        out: list[str] = []
        cursor = None
        for _ in range(50):
            page = await c.page(kind, cursor)
            out += [x.external_id for x in page.items]
            cursor = page.cursor
            if cursor is None:
                return out
        raise AssertionError("the list never ended")

    return asyncio.run(go())


def test_a_conversation_deleted_on_a_page_already_read_skips_none() -> None:
    listing = Listing(conversations=6, customers=[])
    # #2 goes once page 1 is read: #3 slides back onto page 1, which was read already
    listing.after_read[("/v2/conversations", 1)] = lambda: listing.delete("/v2/conversations", 1002)
    got = every(connector(listing), "tickets")
    assert got == ["1001", "1002", "1003", "1004", "1005", "1006"]


def test_more_deleted_than_a_page_holds_walks_back_further() -> None:
    listing = Listing(conversations=8, customers=[])

    def three_gone() -> None:
        for record in (1001, 1002, 1003):
            listing.delete("/v2/conversations", record)

    listing.after_read[("/v2/conversations", 2)] = three_gone  # #5 slides back to page 1
    got = every(connector(listing), "tickets")
    assert got == [f"{1000 + n}" for n in range(1, 9)]
    assert len(got) == len(set(got))


def test_without_changes_nothing_is_read_twice() -> None:
    listing = Listing(conversations=5, customers=[])
    got = every(connector(listing), "tickets")
    assert got == ["1001", "1002", "1003", "1004", "1005"]
    # each page after the first reads the page before it once more (the overlap)
    assert listing.reads == [("/v2/conversations", n) for n in (1, 2, 1, 3, 2)]


def test_a_customer_deleted_mid_list_skips_none_even_with_equal_dates() -> None:
    same = "2025-02-01T10:00:00Z"
    listing = Listing(
        conversations=0,
        customers=[(1, "2025-01-01T00:00:00Z"), (2, same), (3, same), (4, same),
                   (5, "2025-03-01T00:00:00Z")],
    )  # fmt: skip
    listing.after_read[("/v2/customers", 1)] = lambda: listing.delete("/v2/customers", 1)
    got = every(connector(listing), "contacts")
    assert got == ["1", "2", "3", "4", "5"]


def test_a_conversation_added_while_paging_is_read_once() -> None:
    listing = Listing(conversations=4, customers=[])

    def a_new_one() -> None:  # a new conversation takes the next number, at the end
        listing.conversations.append({**listing.conversations[-1], "id": 1005, "number": 5})

    listing.after_read[("/v2/conversations", 1)] = a_new_one
    got = every(connector(listing), "tickets")
    assert got == ["1001", "1002", "1003", "1004", "1005"]


def test_a_cursor_from_before_the_overlap_still_reads_on() -> None:
    listing = Listing(conversations=4, customers=[])
    page = asyncio.run(connector(listing).page("tickets", {"page": 2}))
    assert [t.external_id for t in page.items] == ["1003", "1004"] and page.cursor is None
