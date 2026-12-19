"""The rules for a customer's files in the portal and the form they come in (no database)."""

import pytest

from cedesk.helpdesk.domain import portal as rules
from cedesk.helpdesk.domain import portal_form
from cedesk.helpdesk.domain.attachments import ReceivedFile

BOUNDARY = "XyZ"
TYPE = f"multipart/form-data; boundary={BOUNDARY}"


def file(name: str, size: int = 3) -> ReceivedFile:
    return ReceivedFile(name, "application/octet-stream", b"a" * size)


def form(*parts: tuple[str, bytes]) -> bytes:
    out = b""
    for head, data in parts:
        out += f"--{BOUNDARY}\r\n{head}\r\n\r\n".encode() + data + b"\r\n"
    return out + f"--{BOUNDARY}--\r\n".encode()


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
