"""A form with files (a multipart/form-data body), from a customer: text fields by name, and
the parts named `files` that carry a file name.

The body is split here, on its own boundary only, and never more than one level deep: a
general MIME parser follows nested parts, which lets a stranger's body cost far more time
than its size. Only each part's header block goes to the standard library. Text is read as
UTF-8 whatever charset is named: some codecs (punycode) take quadratic time."""

from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.parser import Parser

from cedesk.helpdesk.domain.attachments import DEFAULT_MIME, ReceivedFile
from cedesk.helpdesk.domain.portal import FORM_PARTS_MAX

FILES_FIELD = "files"
_HEAD_MAX = 4096
_CONTENT_TYPE_MAX = 500  # a long one takes the standard library seconds to read
_UNREADABLE = "The form can't be read."


@dataclass(frozen=True)
class PortalForm:
    fields: dict[str, str]
    files: list[ReceivedFile]


def _boundary(content_type: str) -> bytes:
    if len(content_type) > _CONTENT_TYPE_MAX:
        raise ValueError(_UNREADABLE)
    boundary = None
    if content_type.lower().startswith("multipart/form-data"):
        try:
            header = Parser(policy=policy.HTTP).parsestr(
                f"Content-Type: {content_type}\r\n\r\n", headersonly=True
            )
            assert isinstance(header, EmailMessage)
            boundary = header.get_boundary()
        except Exception as exc:
            raise ValueError(_UNREADABLE) from exc
    if not boundary or len(boundary) > 200 or not boundary.isascii():
        raise ValueError("Send the message as a form with files.")
    return boundary.encode("ascii")


def _parts(boundary: bytes, body: bytes | bytearray) -> list[tuple[bytes, bytes]]:
    """(header block, content) of each part."""
    # One split per allowed part, the preamble, the closing line and one too many.
    pieces = (b"\r\n" + body).split(b"\r\n--" + boundary, FORM_PARTS_MAX + 2)
    parts: list[tuple[bytes, bytes]] = []
    for piece in pieces[1:]:
        if piece.startswith(b"--"):
            return parts
        if len(parts) == FORM_PARTS_MAX:
            raise ValueError("The form has too many parts.")
        head, blank, content = piece.partition(b"\r\n\r\n")
        if not blank or not head.startswith(b"\r\n") or len(head) > _HEAD_MAX:
            raise ValueError(_UNREADABLE)
        parts.append((bytes(head[2:]), bytes(content)))
    raise ValueError(_UNREADABLE)  # no closing line: cut off, or not this boundary


def parse(content_type: str, body: bytes | bytearray) -> PortalForm:
    """Raises ValueError, and nothing else, when this isn't a form that can be read."""
    fields: dict[str, str] = {}
    files: list[ReceivedFile] = []
    for head, content in _parts(_boundary(content_type), body):
        try:
            part = Parser(policy=policy.HTTP).parsestr(
                head.decode("utf-8", "replace") + "\r\n\r\n", headersonly=True
            )
            assert isinstance(part, EmailMessage)
            name = part.get_param("name", header="content-disposition")
            if not isinstance(name, str):
                continue
            filename = part.get_filename()
            if filename is None:
                if name not in fields:
                    fields[name] = content.decode("utf-8", "replace")
            elif name == FILES_FIELD and (filename or content):  # not an unchosen file input
                kind = part.get_content_type() if part["content-type"] else DEFAULT_MIME
                files.append(ReceivedFile(filename, kind, content))
        except Exception as exc:
            raise ValueError(_UNREADABLE) from exc
    return PortalForm(fields, files)
