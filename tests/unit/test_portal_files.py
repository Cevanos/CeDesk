"""The rules for a customer's files in the portal and the form they come in (no database)."""

import asyncio
from uuid import uuid4

import pytest
from fastapi import Request
from pydantic import ValidationError

from cedesk.helpdesk.api import multipart
from cedesk.helpdesk.api.public import FormIn
from cedesk.helpdesk.domain import portal as rules
from cedesk.helpdesk.domain import portal_form
from cedesk.helpdesk.domain.attachments import ReceivedFile
from cedesk.helpdesk.service.errors import Invalid, TooLarge, TooManyAttempts

BOUNDARY = "XyZ"
TYPE = f"multipart/form-data; boundary={BOUNDARY}"


def file(name: str, size: int = 3) -> ReceivedFile:
    return ReceivedFile(name, "application/octet-stream", b"a" * size)


def form(*parts: tuple[str, bytes]) -> bytes:
    out = [f"--{BOUNDARY}\r\n{head}\r\n\r\n".encode() + data + b"\r\n" for head, data in parts]
    return b"".join(out) + f"--{BOUNDARY}--\r\n".encode()


def field(name: str) -> str:
    return f'Content-Disposition: form-data; name="{name}"'


def upload(name: str, filename: str, mime: str = "image/png") -> str:
    disposition = f'Content-Disposition: form-data; name="{name}"; filename="{filename}"'
    return f"{disposition}\r\nContent-Type: {mime}"


def test_good_files_pass() -> None:
    assert rules.check_files([file("a.png"), file("b.pdf"), file("noext")]) is None
    assert rules.check_files([]) is None


@pytest.mark.parametrize(
    ("files", "words"),
    [
        ([file("a.png")] * 6, "at most 5"),
        ([file("a.png", 0)], "a.png is empty"),
        ([file("big.png", 11 * 1024 * 1024)], "larger than 10 MB"),
        ([file("run.EXE")], "isn't allowed"),
        ([file("a.tar.sh")], "isn't allowed"),
        ([file("setup.exe.")], "isn't allowed"),
        ([file("setup.exe  ")], "isn't allowed"),
        ([file("run.HTA")], "isn't allowed"),
        ([file("x" + str(n), 7_000_000) for n in range(3)], "20 MB together"),
    ],
)
def test_refused_files_say_why(files: list[ReceivedFile], words: str) -> None:
    assert words in (rules.check_files(files) or "")


def test_a_name_that_only_looks_like_a_type_is_fine() -> None:
    assert rules.check_files([file("sh"), file("exe"), file("notes.shx")]) is None


def test_a_smaller_server_limit_is_respected() -> None:
    assert rules.check_files([file("a.png", 2000)], max_file_bytes=1024 * 1024) is None
    assert "larger than 1 MB" in (
        rules.check_files([file("a.png", 2 * 1024 * 1024)], 1024 * 1024) or ""
    )


def test_a_form_gives_fields_and_files_with_binary_bytes_intact() -> None:
    data = b"\x89PNG\r\n\x00\xff\xfe\r\n--not-a-boundary"
    body = form(
        (field("body"), "Héllo wörld".encode()),
        (upload("files", "a.png"), data),
        (upload("files", "b.txt", "text/plain"), b"hi"),
        (field("body"), b"second value ignored"),
    )
    got = portal_form.parse(TYPE, body)
    assert got.fields == {"body": "Héllo wörld"}
    assert [(f.name, f.mime, f.data) for f in got.files] == [
        ("a.png", "image/png", data),
        ("b.txt", "text/plain", b"hi"),
    ]


def test_only_parts_named_files_are_files() -> None:
    body = form((upload("avatar", "me.png"), b"x"), (field("files"), b"text, not a file"))
    got = portal_form.parse(TYPE, body)
    assert got.files == []
    assert got.fields == {"files": "text, not a file"}


def test_not_a_form_is_refused() -> None:
    for content_type in ("application/json", "multipart/form-data", "text/plain; boundary=x"):
        with pytest.raises(ValueError):
            portal_form.parse(content_type, b"{}")


def test_too_many_parts_are_refused() -> None:
    body = form(*[(field(f"f{n}"), b"v") for n in range(rules.FORM_PARTS_MAX + 1)])
    with pytest.raises(ValueError, match="too many"):
        portal_form.parse(TYPE, body)


def test_a_file_name_with_a_folder_is_kept_for_the_service_to_clean() -> None:
    got = portal_form.parse(TYPE, form((upload("files", "..\\..\\evil.png"), b"x")))
    assert [f.name for f in got.files]  # cleaned later by clean_name before it is stored


def test_an_unchosen_file_input_is_skipped_and_a_missing_type_is_plain_bytes() -> None:
    body = form(
        (upload("files", ""), b""),
        ('Content-Disposition: form-data; name="files"; filename="raw.bin"', b"abc"),
    )
    got = portal_form.parse(TYPE, body)
    assert [(f.name, f.mime) for f in got.files] == [("raw.bin", "application/octet-stream")]


def test_a_cut_off_or_nested_form_is_refused_or_kept_flat() -> None:
    whole = form((field("body"), b"hi"))
    with pytest.raises(ValueError, match="can't be read"):
        portal_form.parse(TYPE, whole[: -len(f"--{BOUNDARY}--\r\n")])
    with pytest.raises(ValueError, match="too many"):
        portal_form.parse(TYPE, form(*[(field("f"), b"v")] * 100_000))
    nested = (
        'Content-Disposition: form-data; name="files"; filename="a.eml"\r\n'
        "Content-Type: multipart/mixed; boundary=in"
    )
    inner = b"--in\r\n\r\nx\r\n--in--"
    assert [f.data for f in portal_form.parse(TYPE, form((nested, inner))).files] == [inner]


@pytest.mark.parametrize("charset", ["punycode", "nope"])
def test_the_senders_charset_is_ignored(charset: str) -> None:
    head = f"{field('body')}\r\nContent-Type: text/plain; charset={charset}"
    assert portal_form.parse(TYPE, form((head, "é-a".encode()))).fields == {"body": "é-a"}


def public(name: str, data: bytes) -> str | None:
    return rules.check_public_files([ReceivedFile(name, "text/html", data)])


def test_the_public_form_takes_listed_types_whose_content_matches() -> None:
    assert public("a.PNG", b"\x89PNG\r\n\x1a\nx") is None
    assert public("a.webp", b"RIFF0000WEBPx") is None
    assert public("a.pdf", b"%PDF-1.4") is None
    assert public("a.txt", b"hello") is None
    for name, data in (("a.html", b"<b>"), ("a.svg", b"<svg/>"), ("noext", b"x"), ("a.zip", b"PK")):
        assert "Use an image" in (public(name, data) or "")
    for name, data in (("a.png", b"<html>"), ("a.webp", b"RIFF0000WAVE"), ("a.txt", b"a\x00b")):
        assert "doesn't match" in (public(name, data) or "")
    assert "isn't allowed" in (public("a.exe", b"MZ") or "")


def test_a_public_file_is_stored_with_the_type_of_its_name() -> None:
    assert rules.public_file(ReceivedFile("a.Pdf. ", "text/html", b"x")).mime == "application/pdf"


def test_upload_slots_are_limited_and_given_back() -> None:
    slots = multipart.UploadSlots(total=2)
    ws, other = uuid4(), uuid4()
    with slots.hold("a", ws):
        for _ in range(2):  # the same address again, refused without losing its slot
            with pytest.raises(TooManyAttempts), slots.hold("a", ws):
                pass
        with slots.hold("b", other), pytest.raises(TooManyAttempts), slots.hold("c", other):
            pass
    with pytest.raises(RuntimeError), slots.hold("a", ws):
        raise RuntimeError
    with slots.hold("a", ws), slots.hold("c", other):
        pass


def test_one_workspace_cannot_take_every_upload_slot() -> None:
    slots = multipart.UploadSlots()
    ws = uuid4()
    with slots.hold("a", ws), slots.hold("b", ws):
        with pytest.raises(TooManyAttempts), slots.hold("c", ws):
            pass
        with slots.hold("c", uuid4()):
            pass


def upload_request(*chunks: bytes, stall: bool = False) -> Request:
    left = list(chunks)

    async def receive() -> dict[str, object]:
        if not left and stall:
            await asyncio.sleep(60)
        body = left.pop(0) if left else b""
        return {"type": "http.request", "body": body, "more_body": bool(left) or stall}

    headers = [(b"content-type", TYPE.encode())]
    return Request({"type": "http", "method": "POST", "headers": headers}, receive)


async def test_a_form_body_is_cut_off_at_the_cap_and_at_the_deadline() -> None:
    got = await multipart.read_form(upload_request(form((field("body"), b"hi"))), seconds=5)
    assert got.fields == {"body": "hi"}
    with pytest.raises(TooLarge):
        await multipart.read_form(upload_request(b"x" * rules.FORM_MAX_BYTES, b"x"))
    with pytest.raises(Invalid, match="too long"):
        await multipart.read_form(upload_request(b"x", stall=True), seconds=0.05)


async def test_a_sender_that_stops_is_cut_off_before_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multipart, "PUBLIC_GRACE_SECONDS", 0.05)
    with pytest.raises(Invalid, match="too long"):
        async with asyncio.timeout(5):
            await multipart.read_form(upload_request(b"x", stall=True), seconds=60)


@pytest.mark.parametrize("bad", ["a\x00", "\ud800"])
def test_the_web_form_refuses_text_that_cannot_be_saved(bad: str) -> None:
    for more in ({"message": bad}, {"fields": {"order_id": bad}}, {"fields": {bad: "x"}}):
        with pytest.raises(ValidationError):
            FormIn.model_validate({"email": "a@b.co", "message": "Hello", **more})
