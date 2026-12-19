"""A portal form with files (a multipart/form-data body), read with the standard library
(no extra package, as for incoming email): text fields by name, and the parts named
`files` that carry a file name."""

from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

from cedesk.helpdesk.domain.attachments import DEFAULT_MIME, ReceivedFile
from cedesk.helpdesk.domain.portal import FORM_PARTS_MAX

FILES_FIELD = "files"


@dataclass(frozen=True)
class PortalForm:
    fields: dict[str, str]
    files: list[ReceivedFile]


def parse(content_type: str, body: bytes | bytearray) -> PortalForm:
    """Raises ValueError when this isn't a form or has too many parts."""
    if not content_type.lower().startswith("multipart/form-data") or "boundary=" not in (
        content_type.lower()
    ):
        raise ValueError("Send the message as a form with files.")
    message = BytesParser(policy=policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1", "replace") + b"\r\n\r\n" + body
    )
    if not isinstance(message, EmailMessage) or not message.is_multipart():
        raise ValueError("The form can't be read.")
    parts = list(message.iter_parts())
    if len(parts) > FORM_PARTS_MAX:
        raise ValueError("The form has too many parts.")
    fields: dict[str, str] = {}
    files: list[ReceivedFile] = []
    for part in parts:
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True)
        if not isinstance(name, str) or not isinstance(payload, bytes):
            continue
        filename = part.get_filename()
        if filename is not None:
            if filename == "" and not payload:
                continue  # an unchosen file input
            if name == FILES_FIELD:
                kind = part.get_content_type() if part["content-type"] else DEFAULT_MIME
                files.append(ReceivedFile(filename, kind, payload))
        elif name not in fields:
            fields[name] = payload.decode(part.get_content_charset() or "utf-8", "replace")
    return PortalForm(fields, files)
