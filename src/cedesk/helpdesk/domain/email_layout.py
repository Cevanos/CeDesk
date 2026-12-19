"""The HTML part of a ticket email, next to the plain text (which stays as it was).

Three layouts, one fixed design: `render_reply` (A) for what a person or the AI wrote,
`render_notice` (B) for what a rule, a workflow or auto-close sent, and `render_card` (C)
for the system's own emails (codes, links, surveys, reports), which turns the very same
plain text into HTML: no word is added. The text is escaped, blank lines make paragraphs
and web addresses become links. Table layout and inline styles only, as mail clients
need; nothing is fetched from outside.
"""

import html
import re
from collections.abc import Mapping, Sequence

INK = "#1f2937"
MUTED = "#6b7280"
LINE = "#e5e7eb"
ACCENT = "#185fa5"
PAGE = "#f4f5f7"
FONT = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
STATUS_WORDS: Mapping[str, str] = {
    "open": "Open",
    "pending": "Waiting on you",
    "resolved": "Resolved",
}

_URL = re.compile(r"https?://[^\s<>\"']+")
_TRAILING = ".,;:!?]}"


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _extra_bracket(url: str) -> bool:
    """A closing bracket the address does not open: "(see https://a.test)" but not "/Foo_(bar)"."""
    return url.endswith(")") and url.count(")") > url.count("(")


def _linked(line: str) -> str:
    out: list[str] = []
    last = 0
    for m in _URL.finditer(line):
        url = m.group(0)
        tail = ""
        while url and (url[-1] in _TRAILING or _extra_bracket(url)):
            tail = url[-1] + tail
            url = url[:-1]
        out.append(_esc(line[last : m.start()]))
        out.append(f'<a href="{_esc(url)}" style="color:{ACCENT};">{_esc(url)}</a>{_esc(tail)}')
        last = m.end()
    out.append(_esc(line[last:]))
    return "".join(out)


def paragraphs(text: str) -> str:
    """The text as `<p>` blocks: a blank line starts a new one, a line break stays one."""
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    style = f"margin:0 0 14px;font-size:15px;line-height:1.6;color:{INK};"
    return "".join(
        f'<p style="{style}">' + "<br>".join(_linked(x.rstrip()) for x in b.split("\n")) + "</p>"
        for b in blocks
    )


def _note(text: str) -> str:
    return (
        f'<p style="margin:0 0 14px;font-size:13px;line-height:1.5;color:{MUTED};">'
        + "<br>".join(_esc(x.rstrip()) for x in text.strip().split("\n"))
        + "</p>"
    )


def _link_line(link: str | None, body: str, label: str) -> str:
    """The link's button, unless there is no link or the text already holds it."""
    if not link or link in body:
        return ""
    return (
        f'<a href="{_esc(link)}" style="font-size:13px;color:{ACCENT};'
        f'text-decoration:none;">{_esc(label)}</a>'
    )


def _page(inner: str) -> str:
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        f'<body style="margin:0;padding:0;background:{PAGE};">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="background:{PAGE};"><tr><td align="center" style="padding:24px 12px;">'
        '<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" '
        f'style="width:100%;max-width:600px;background:#ffffff;border:1px solid {LINE};'
        f'border-radius:8px;font-family:{FONT};color:{INK};">{inner}</table>'
        "</td></tr></table></body></html>"
    )


def _row(content: str, pad: str = "24px 28px") -> str:
    return f'<tr><td style="padding:{pad};">{content}</td></tr>'


def _ai(ai_label: str | None) -> str:
    return _note(f"({ai_label})") if ai_label else ""


def render_reply(
    *,
    body: str,
    agent_name: str,
    brand_name: str,
    signature: str,
    ticket_label: str,
    link: str | None,
    ai_label: str | None,
    link_label: str = "View conversation",
) -> str:
    """Layout A: the words, who wrote them, the signature, and the ticket at the foot."""
    initial = _esc((agent_name.strip()[:1] or brand_name.strip()[:1] or "?").upper())
    brand_line = (
        f'<div style="font-size:13px;color:{MUTED};">{_esc(brand_name)}</div>' if brand_name else ""
    )
    who = (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td width="36" height="36" align="center" style="width:36px;height:36px;'
        f"border-radius:18px;background:{ACCENT};color:#ffffff;font-size:14px;"
        f'font-weight:bold;">{initial}</td>'
        '<td style="padding-left:12px;">'
        f'<div style="font-size:14px;font-weight:bold;color:{INK};">{_esc(agent_name)}</div>'
        f"{brand_line}</td></tr></table>"
    )
    parts = [_row(paragraphs(body) + _ai(ai_label), "28px 28px 8px")]
    parts.append(_row(who, "8px 28px 16px"))
    if signature.strip():
        parts.append(_row(_note(signature), "0 28px 8px"))
    foot = (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        f'<tr><td style="font-size:12px;color:{MUTED};">Ticket {_esc(ticket_label)}</td>'
        f'<td align="right">{_link_line(link, body, link_label)}</td></tr></table>'
    )
    parts.append(f'<tr><td style="padding:14px 28px;border-top:1px solid {LINE};">{foot}</td></tr>')
    return _page("".join(parts))


def render_notice(
    *,
    body: str,
    brand_name: str,
    subject: str,
    ticket_label: str,
    status: str | None,
    signature: str,
    link: str | None,
    ai_label: str | None,
    link_label: str = "View conversation",
) -> str:
    """Layout B: a header with the sender, the subject, the text, the ticket facts and a
    button to the ticket's page."""
    head = (
        f'<tr><td style="background:{INK};padding:16px 28px;border-radius:8px 8px 0 0;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        f'<tr><td style="font-size:15px;font-weight:bold;color:#ffffff;">{_esc(brand_name)}</td>'
        f'<td align="right" style="font-size:12px;color:#d1d5db;">{_esc(ticket_label)}</td>'
        "</tr></table></td></tr>"
    )
    title = (
        f'<p style="margin:0 0 14px;font-size:19px;font-weight:bold;color:{INK};">'
        f"{_esc(subject.strip() or 'Your request')}</p>"
    )
    facts = [("Ticket", ticket_label)]
    if status:
        facts.append(("Status", STATUS_WORDS.get(status, status.capitalize())))
    table = (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="margin:6px 0 18px;border:1px solid {LINE};border-radius:6px;">'
        + "".join(
            f'<tr><td width="110" style="padding:8px 14px;font-size:13px;color:{MUTED};">'
            f'{_esc(k)}</td><td style="padding:8px 14px;font-size:13px;color:{INK};">'
            f"{_esc(v)}</td></tr>"
            for k, v in facts
        )
        + "</table>"
    )
    button = ""
    if link and link not in body:
        button = (
            f'<a href="{_esc(link)}" style="display:inline-block;background:{INK};'
            "color:#ffffff;font-size:14px;font-weight:bold;text-decoration:none;"
            f'padding:11px 20px;border-radius:6px;">{_esc(link_label)}</a>'
        )
    main = title + paragraphs(body) + _ai(ai_label) + table + button
    parts = [head, _row(main)]
    if signature.strip():
        parts.append(_row(_note(signature), "0 28px 22px"))
    return _page("".join(parts))


_RATING_LINE = re.compile(r"^\s*([1-5]) ([\u2605\u2606]{5})\s+(https?://\S+)$")
_CODE_LINE = re.compile(r"^ {4}\S.*$")


def _head(brand: str, tag: str) -> str:
    return (
        f'<tr><td style="background:{INK};padding:16px 28px;border-radius:8px 8px 0 0;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        f'<tr><td style="font-size:15px;font-weight:bold;color:#ffffff;">{_esc(brand)}</td>'
        f'<td align="right" style="font-size:12px;color:#d1d5db;">{_esc(tag)}</td>'
        "</tr></table></td></tr>"
    )


def _paragraph(lines: Sequence[str]) -> str:
    style = f"margin:0 0 14px;font-size:15px;line-height:1.6;color:{INK};"
    return f'<p style="{style}">' + "<br>".join(_linked(x.rstrip()) for x in lines) + "</p>"


def _code_box(code: str) -> str:
    return (
        f'<div style="margin:4px 0 18px;padding:16px;text-align:center;background:{PAGE};'
        f"border:1px solid {LINE};border-radius:6px;font-size:28px;letter-spacing:4px;"
        f'font-family:Consolas,Menlo,monospace;color:{INK};">{_esc(code.strip())}</div>'
    )


def _ratings(lines: Sequence[str], base: str) -> str | None:
    """The survey's five links as five cells, the highest first, as the text lists them."""
    cells = []
    for line in lines:
        m = _RATING_LINE.match(line)
        if m is None or not m.group(3).startswith(base):
            return None
        cells.append(
            f'<td align="center" style="border:1px solid {LINE};border-radius:6px;">'
            f'<a href="{_esc(m.group(3))}" style="display:block;padding:10px 0;'
            f'text-decoration:none;color:{ACCENT};">'
            f'<span style="font-size:20px;font-weight:bold;color:{INK};">{m.group(1)}</span>'
            f'<br><span style="font-size:11px;">{m.group(2)}</span></a></td>'
        )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="6" border="0" '
        f'style="margin:0 0 14px;"><tr>{"".join(cells)}</tr></table>'
    )


def render_card(
    *, brand: str, tag: str, text: str, rating_base: str | None = None, code_box: bool = False
) -> str:
    """Layout C: a header with the brand and a tag, then the email's own text as it is.
    `code_box`: a lone line indented by four spaces is a code (only the emails that hold
    one ask for it, as people can type into the others). `rating_base`: the survey's
    address; a block of "N stars link" lines whose links all start with it becomes five
    cells, so typed text cannot make a rating link that goes elsewhere."""
    parts = [_head(brand, tag)]
    body = []
    for block in re.split(r"\n[ \t]*\n", text.strip("\n")):
        lines = [x for x in block.split("\n") if x.strip()]
        if not lines:
            continue
        strip = (
            _ratings(lines, rating_base)
            if rating_base and all(_RATING_LINE.match(x) for x in lines)
            else None
        )
        if strip is not None:
            body.append(strip)
        elif code_box and len(lines) == 1 and _CODE_LINE.match(lines[0]):
            body.append(_code_box(lines[0]))
        else:
            body.append(_paragraph(lines))
    parts.append(_row("".join(body)))
    return _page("".join(parts))


def render_transcript(
    *, brand: str, tag: str, head: str, left_out: int, entries: Sequence[tuple[str, str]]
) -> str:
    """The transcript: the ticket's title, then one block per message, oldest first.
    `entries`: ("who · when", text). What people typed is only ever escaped text here."""
    note = f"({left_out} earlier messages are not included.)"
    items = [_paragraph([head])]
    if left_out:
        items.append(_paragraph([note]))
    for who, text in entries:
        items.append(
            f'<div style="margin:0 0 12px;padding:10px 14px;border:1px solid {LINE};'
            f'border-radius:6px;"><div style="font-size:12px;color:{MUTED};'
            f'margin-bottom:4px;">{_esc(who)}</div>'
            f'<div style="font-size:14px;line-height:1.5;color:{INK};">'
            + "<br>".join(_linked(x.rstrip()) for x in text.split("\n"))
            + "</div></div>"
        )
    return _page(_head(brand, tag) + _row("".join(items)))
