"""Imports from uploaded export files (import plan Phase 1): the rules that need no
database, no storage and no network.

An Admin uploads an export (one or more files, each sent in parts of at most 8 MiB) instead
of giving CeDesk an API key. This module holds what every file format shares:

- the limits (part size, upload size, ZIP members, ratio and total, record size, depth);
- the shape of an upload (`FileEntry`, `ExportSet`) and what is wrong with it (`FileProblem`);
- the checks of a file list (`check_upload`, `check_set`) and of a ZIP member
  (`check_zip_entry`), made before any byte of a member is inflated;
- the registry of file-kind detectors (`FILE_KINDS`), empty here: a format (Phase 3 on)
  registers its own.

Nothing here names a help desk: the formats that read a vendor's export live elsewhere.
"""

import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

MIB = 1024 * 1024
GIB = 1024 * MIB

PART_BYTES = 8 * MIB  # the part size the uploader sends (the last part of a file is smaller)
UPLOAD_MAX_BYTES = 20 * GIB  # all the files of one upload together
ZIP_MAX_MEMBERS = 250_000
ZIP_MAX_RATIO = 100  # uncompressed / compressed, per member
ZIP_MAX_UNCOMPRESSED = 50 * GIB  # all the members of one upload's ZIP files together
ZIP_RATIO_FLOOR = MIB  # a member smaller than this is never refused for its ratio
RECORD_MAX_BYTES = 64 * MIB  # one NDJSON line, JSON array element, CSV row or XML record
DEPTH_MAX = 200  # nesting of one JSON record or XML record
FILES_MAX = 50  # files in one upload
NAME_MAX = 200


@dataclass(frozen=True)
class Limits:
    """What one upload and the reading of its files may use. From `Settings.import_*`."""

    part_bytes: int = PART_BYTES
    upload_max_bytes: int = UPLOAD_MAX_BYTES
    zip_max_members: int = ZIP_MAX_MEMBERS
    zip_max_ratio: int = ZIP_MAX_RATIO
    zip_max_uncompressed: int = ZIP_MAX_UNCOMPRESSED
    record_max_bytes: int = RECORD_MAX_BYTES
    depth_max: int = DEPTH_MAX
    files_max: int = FILES_MAX

    def __post_init__(self) -> None:
        if self.part_bytes < 1024:
            raise ValueError("An upload part must be at least 1 KiB.")
        if self.upload_max_bytes < self.part_bytes:
            raise ValueError("The upload limit must be at least one part.")
        if self.zip_max_members < 1 or self.zip_max_ratio < 1 or self.zip_max_uncompressed < 1:
            raise ValueError("ZIP limits must be positive.")


@dataclass(frozen=True)
class FileProblem:
    """Something wrong with an uploaded file, in words an Admin can act on. `line`: the line
    (or record) it is on, when there is one; `member`: the ZIP member it is in."""

    file: str
    reason: str
    line: int | None = None
    member: str | None = None
    code: str | None = None  # what kind of problem, for the few the Admin may continue past
    acceptable: bool = False  # the Admin may continue anyway (`complete` with `accept`)

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"file": self.file, "reason": self.reason}
        if self.line is not None:
            out["line"] = self.line
        if self.member is not None:
            out["member"] = self.member
        if self.code is not None:
            out["code"] = self.code
        if self.acceptable:
            out["acceptable"] = True
        return out

    def __str__(self) -> str:
        where = self.file + (f" ({self.member})" if self.member else "")
        if self.line is not None:
            where += f", line {self.line}"
        return f"{where}: {self.reason}"


BAD_LINKS = "bad_attachment_links"
ACCEPTABLE_CODES = frozenset({BAD_LINKS})
SAMPLES_SHOWN = 5
_SAMPLE_CHARS = 60


def link_sample(where: str, link: str) -> str:
    """A bad link as the Admin reads it: where it is and its scheme and host only. Never a
    path, query or user:password, where a signed link keeps its token."""
    scheme, sep, rest = link.strip().partition("://")
    host = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].rsplit("@", 1)[-1]
    return f"{where}: {(scheme + sep + host)[:_SAMPLE_CHARS]}"


def bad_links_result(
    count: int, samples: Sequence[str], accepted: frozenset[str]
) -> tuple[list[FileProblem], list[str]]:
    """What an upload check says about attachment links that aren't web addresses at all:
    a problem the Admin may continue past, or, once they have, a warning. Either way the
    link stays on its ticket as plain text and is not copied."""
    if not count:
        return [], []
    if BAD_LINKS in accepted:
        return [], [f"{count} attachment link(s) aren't valid web addresses: kept as plain "
                    "links, not copied."]  # fmt: skip
    shown = list(samples)[:SAMPLES_SHOWN]
    more = f" and {count - len(shown)} more" if count > len(shown) else ""
    reason = (
        f"{count} attachment link(s) aren't valid web addresses ({'; '.join(shown)}{more}). "
        "If you continue, they are kept as plain links on their tickets, not copied."
    )
    return [FileProblem("", reason, code=BAD_LINKS, acceptable=True)], []


class BadExport(Exception):
    """A file can't be read as its format says. Carries the problem, never file content."""

    def __init__(self, problem: FileProblem) -> None:
        super().__init__(str(problem))
        self.problem = problem


@dataclass(frozen=True)
class FileEntry:
    """One file of an upload. `parts`: how many parts it is sent in; `sha256`: of the whole
    file, recorded when the upload is complete (empty before)."""

    name: str
    size: int
    parts: int
    part_size: int
    kind: str = ""
    sha256: str = ""

    def part_length(self, n: int) -> int:
        """The length part `n` (from 0) must have: `part_size`, except the last."""
        if n < 0 or n >= self.parts:
            raise ValueError("No such part.")
        if n < self.parts - 1:
            return self.part_size
        return self.size - self.part_size * (self.parts - 1)


@dataclass(frozen=True)
class ExportSet:
    """An upload's files, as a format's `validate` sees them."""

    format: str
    files: Sequence[FileEntry] = field(default_factory=tuple)


def parts_for(size: int, part_bytes: int) -> int:
    return max(1, -(-size // part_bytes))


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def clean_name(name: str) -> str:
    """A file name as a label: never used to build a path or a storage key."""
    return _CONTROL.sub("", name).strip()[:NAME_MAX]


def check_upload(files: Sequence[Mapping[str, Any]], limits: Limits) -> list[FileProblem]:
    """What is wrong with the list of files an Admin is about to upload (names and sizes),
    before any byte is sent."""
    problems: list[FileProblem] = []
    if not files:
        return [FileProblem("", "Add at least one file.")]
    if len(files) > limits.files_max:
        problems.append(FileProblem("", f"At most {limits.files_max} files in one upload."))
    total = 0
    for f in files:
        name = clean_name(str(f.get("name") or ""))
        size = f.get("size")
        if not name:
            problems.append(FileProblem("", "A file has no name."))
            continue
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            problems.append(FileProblem(name, "The file is empty."))
            continue
        total += size
    if total > limits.upload_max_bytes:
        problems.append(
            FileProblem("", f"The files are larger than {limits.upload_max_bytes // GIB} GiB.")
        )
    return problems


def check_set(files: Sequence[FileEntry]) -> list[FileProblem]:
    """Problems of a complete upload as a whole: the same name twice, the same file twice."""
    problems: list[FileProblem] = []
    names: set[str] = set()
    hashes: dict[str, str] = {}
    for f in files:
        key = f.name.casefold()
        if key in names:
            problems.append(FileProblem(f.name, "Two files have this name. Remove one."))
        names.add(key)
        if f.sha256:
            first = hashes.get(f.sha256)
            if first is not None:
                problems.append(
                    FileProblem(f.name, f"This is the same file as {first}. Remove one.")
                )
            else:
                hashes[f.sha256] = f.name
    return problems


# ZIP members (checked from the central directory, before anything is inflated)

_DRIVE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class ZipEntry:
    """What a ZIP's central directory says about one member."""

    name: str
    file_size: int
    compress_size: int
    flag_bits: int = 0
    external_attr: int = 0

    @property
    def is_dir(self) -> bool:
        return self.name.endswith("/")


def check_zip_entry(entry: ZipEntry, limits: Limits, *, file: str) -> FileProblem | None:
    """Why a member can't be read, or None. The name is a label only (nothing is ever written
    to disk), but a name that tries to leave its folder says the file wasn't made by an
    exporter: the whole file is refused."""
    name = entry.name
    problem = None
    if not name or "\x00" in name:
        problem = "A member has no name."
    elif name.startswith(("/", "\\")) or _DRIVE.match(name):
        problem = "A member's path is absolute."
    elif ".." in re.split(r"[\\/]", name):
        problem = "A member's path leaves its folder (..)."
    elif stat.S_ISLNK(entry.external_attr >> 16):
        problem = "A member is a symbolic link."
    elif entry.flag_bits & 0x1:
        problem = "A member is encrypted. Export the file again without a password."
    elif name.lower().endswith(".zip"):
        problem = "A member is itself a ZIP file. Upload the files inside it instead."
    elif entry.file_size > ZIP_RATIO_FLOOR and entry.file_size > limits.zip_max_ratio * max(
        1, entry.compress_size
    ):
        problem = "A member expands too much to be real data (a ZIP bomb)."
    if problem is None:
        return None
    return FileProblem(file, problem, member=clean_name(name) or None)


def check_zip_set(
    entries: Sequence[ZipEntry], limits: Limits, *, file: str, inflated_before: int = 0
) -> list[FileProblem]:
    """The member count and the total size once inflated (with what the upload's other ZIP
    files inflate to, `inflated_before`)."""
    problems = []
    if len(entries) > limits.zip_max_members:
        problems.append(
            FileProblem(file, f"The ZIP file has more than {limits.zip_max_members} members.")
        )
    total = inflated_before + sum(e.file_size for e in entries)
    if total > limits.zip_max_uncompressed:
        problems.append(
            FileProblem(
                file, f"The ZIP files expand to more than {limits.zip_max_uncompressed // GIB} GiB."
            )
        )
    return problems


def inflate_limit(entry: ZipEntry, limits: Limits) -> int:
    """The most bytes a member may inflate to while it is read: what its header says, and
    never more than the ratio allows (a header that lies is caught while inflating)."""
    by_ratio = max(ZIP_RATIO_FLOOR, limits.zip_max_ratio * max(1, entry.compress_size))
    return min(entry.file_size, by_ratio)


# Which kind of data a file holds: a registry, filled by the formats (none here)


class KindDetector(Protocol):
    def __call__(self, name: str, head: bytes) -> str | None:
        """The kind of data in a file (or ZIP member) named `name` whose first bytes are
        `head`, or None when this detector doesn't know it."""
        ...


FILE_KINDS: dict[str, KindDetector] = {}
"""Format id -> its detector. Empty in production until a format registers one."""


def detect_kind(format_id: str, name: str, head: bytes) -> str | None:
    detector = FILE_KINDS.get(format_id)
    return None if detector is None else detector(name, head)


def is_file_mode(settings: Mapping[str, Any] | None) -> bool:
    """A connection made from uploaded files (not from an API key, not a CSV upload)."""
    return settings is not None and settings.get("mode") == "export"


def upload_state(settings: Mapping[str, Any] | None) -> str | None:
    """`receiving` or `complete` for a file-mode connection, else None."""
    if not is_file_mode(settings):
        return None
    assert settings is not None
    upload = settings.get("upload") or {}
    return str(upload.get("state") or "receiving")


def part_key(prefix: str, file_index: int, n: int) -> str:
    return f"{prefix}/{file_index}/{n}"


def stored_keys(settings: Mapping[str, Any] | None) -> list[str]:
    """Every storage key an uploaded-files connection may hold (its parts), from its
    settings alone. Deleting a key that holds nothing is not an error."""
    if not is_file_mode(settings):
        return []
    assert settings is not None
    prefix = (settings.get("upload") or {}).get("prefix")
    if not prefix:
        return []
    keys = []
    for i, f in enumerate(settings.get("files") or []):
        for n in range(int(f.get("parts") or 0)):
            keys.append(part_key(str(prefix), i, n))
    return keys
