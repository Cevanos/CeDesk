"""Uploaded export files (import plan Phase 1): the rules that need no database.

Limits, the file list of an upload, duplicates by name and by SHA-256, ZIP member checks made
from the central directory (absolute paths, `..`, drive letters, links, encryption, nested
ZIPs, ratio), the storage keys of an upload, and which connections may keep syncing.
"""

import stat

import pytest

from cedesk.helpdesk.domain import import_files as f
from cedesk.helpdesk.domain import imports as rules
from cedesk.helpdesk.domain.import_files import FileEntry, Limits, ZipEntry

L = Limits()


def test_limits_have_the_plan_defaults_and_refuse_bad_combinations() -> None:
    assert L.part_bytes == 8 * f.MIB
    assert L.upload_max_bytes == 20 * f.GIB
    assert L.zip_max_members == 250_000
    assert L.zip_max_ratio == 100
    assert L.zip_max_uncompressed == 50 * f.GIB
    assert L.record_max_bytes == 64 * f.MIB and L.depth_max == 200
    with pytest.raises(ValueError):
        Limits(part_bytes=10)
    with pytest.raises(ValueError):
        Limits(part_bytes=8 * f.MIB, upload_max_bytes=f.MIB)
    with pytest.raises(ValueError):
        Limits(zip_max_ratio=0)


def test_parts_and_part_lengths() -> None:
    assert f.parts_for(1, 8) == 1
    assert f.parts_for(8, 8) == 1
    assert f.parts_for(9, 8) == 2
    entry = FileEntry("a.ndjson", 20, f.parts_for(20, 8), 8)
    assert [entry.part_length(n) for n in range(entry.parts)] == [8, 8, 4]
    with pytest.raises(ValueError):
        entry.part_length(3)


def test_the_file_list_of_an_upload_is_checked_before_any_byte_is_sent() -> None:
    assert f.check_upload([], L)[0].reason == "Add at least one file."
    assert f.check_upload([{"name": "a", "size": 1}], L) == []
    said = [p.reason for p in f.check_upload([{"name": "", "size": 5}], L)]
    assert said == ["A file has no name."]
    said = [p.reason for p in f.check_upload([{"name": "a", "size": 0}], L)]
    assert said == ["The file is empty."]
    big = Limits(part_bytes=1024, upload_max_bytes=2048)
    said = [p.reason for p in f.check_upload([{"name": "a", "size": 2000},
                                              {"name": "b", "size": 100}], big)]  # fmt: skip
    assert said and "larger than" in said[0]
    many = [{"name": f"{i}", "size": 1} for i in range(L.files_max + 1)]
    assert "At most" in f.check_upload(many, L)[0].reason


def test_names_are_labels_only() -> None:
    assert f.clean_name("  ../a\x00b\n.ndjson ") == "../ab.ndjson"
    assert len(f.clean_name("x" * 500)) == f.NAME_MAX


def test_the_same_name_or_the_same_file_twice_is_a_problem() -> None:
    files = [
        FileEntry("tickets.ndjson", 10, 1, 8, sha256="a" * 64),
        FileEntry("Tickets.NDJSON", 10, 1, 8, sha256="b" * 64),
        FileEntry("copy.ndjson", 10, 1, 8, sha256="a" * 64),
        FileEntry("other.ndjson", 10, 1, 8, sha256="c" * 64),
    ]
    reasons = [(p.file, p.reason) for p in f.check_set(files)]
    assert reasons == [
        ("Tickets.NDJSON", "Two files have this name. Remove one."),
        ("copy.ndjson", "This is the same file as tickets.ndjson. Remove one."),
    ]
    assert f.check_set(files[3:]) == []


def zentry(name: str, **kw: int) -> ZipEntry:
    return ZipEntry(name, kw.get("size", 10), kw.get("csize", 10), kw.get("flags", 0),
                    kw.get("attr", 0))  # fmt: skip


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (zentry("../x.ndjson"), "leaves its folder"),
        (zentry("a/../../x"), "leaves its folder"),
        (zentry("a\\..\\x"), "leaves its folder"),
        (zentry("/etc/passwd"), "absolute"),
        (zentry("\\x"), "absolute"),
        (zentry("C:\\x"), "absolute"),
        (zentry("c:x"), "absolute"),
        (zentry("link", attr=(stat.S_IFLNK | 0o777) << 16), "symbolic link"),
        (zentry("secret.ndjson", flags=0x1), "encrypted"),
        (zentry("inner.ZIP"), "itself a ZIP"),
        (zentry("bomb", size=200 * f.MIB, csize=f.MIB), "ZIP bomb"),
        (zentry(""), "no name"),
    ],
)
def test_bad_zip_members_are_refused_before_inflating(entry: ZipEntry, reason: str) -> None:
    problem = f.check_zip_entry(entry, L, file="export.zip")
    assert problem is not None and reason in problem.reason
    assert problem.file == "export.zip"


def test_good_zip_members_pass() -> None:
    for entry in (
        zentry("tickets.ndjson"),
        zentry("files/a b.png"),
        zentry("dir/"),
        zentry("a..b.txt"),
        zentry("regular", attr=(stat.S_IFREG | 0o644) << 16),
        # Small members never fail on ratio (a file of spaces compresses enormously).
        zentry("tiny", size=f.MIB, csize=1),
        zentry("ok", size=100 * f.MIB, csize=f.MIB),
    ):
        assert f.check_zip_entry(entry, L, file="x.zip") is None, entry


def test_member_count_and_total_size_limits() -> None:
    small = Limits(zip_max_members=2, zip_max_uncompressed=2 * f.MIB)
    three = [zentry(str(i), size=f.MIB) for i in range(3)]
    reasons = [p.reason for p in f.check_zip_set(three, small, file="x.zip")]
    assert any("more than 2 members" in r for r in reasons)
    assert any("expand to more than" in r for r in reasons)
    two = three[:2]
    assert f.check_zip_set(two, small, file="x.zip") == []
    assert f.check_zip_set(two, small, file="x.zip", inflated_before=1)  # with other ZIPs


def test_inflate_limit_is_the_header_and_never_past_the_ratio() -> None:
    assert f.inflate_limit(zentry("a", size=10, csize=5), L) == 10
    honest_header_big = zentry("a", size=500 * f.MIB, csize=f.MIB)
    assert f.inflate_limit(honest_header_big, L) == 100 * f.MIB


def test_file_mode_and_the_keys_an_upload_holds() -> None:
    settings = {
        "mode": "export", "upload": {"state": "receiving", "prefix": "imports/w/c/parts"},
        "files": [{"parts": 2}, {"parts": 1}],
    }  # fmt: skip
    assert f.is_file_mode(settings) and not f.is_file_mode({"file_key": "x"})
    assert not f.is_file_mode(None)
    assert f.upload_state(settings) == "receiving"
    assert f.upload_state({"file_key": "x"}) is None
    assert f.stored_keys(settings) == [
        "imports/w/c/parts/0/0", "imports/w/c/parts/0/1", "imports/w/c/parts/1/0",
    ]  # fmt: skip
    assert f.stored_keys({"file_key": "x"}) == []


def test_kind_detection_is_a_registry_that_is_empty_in_production() -> None:
    assert f.FILE_KINDS == {}
    assert f.detect_kind("anything", "tickets.json", b"[") is None


def test_uploaded_files_never_keep_syncing() -> None:
    assert rules.sync_allowed("zendesk")
    assert rules.sync_allowed("zendesk", {"subdomain": "acme"})
    assert not rules.sync_allowed("zendesk", {"mode": "export"})
    assert not rules.sync_allowed("csv")
    assert not rules.sync_allowed("csv", {"mode": "export"})
    assert rules.SYNC_SOURCES == rules.AVAILABLE_SOURCES  # the tuple itself is unchanged
