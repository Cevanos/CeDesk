"""The self-hosting control center (differentiator plan #10): each check, no database."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from cedesk.helpdesk.domain import ops as rules
from cedesk.helpdesk.domain.ops import OpsResult

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
GB = 1024**3


def test_database() -> None:
    assert rules.database("0090", "0090").result is OpsResult.ok
    behind = rules.database("0089", "0090")
    assert behind.result is OpsResult.problem and "Run the migrations" in behind.detail
    assert rules.database(None, "0090").result is OpsResult.problem


def test_worker() -> None:
    assert rules.worker(NOW - timedelta(seconds=30), NOW).result is OpsResult.ok
    stopped = rules.worker(NOW - timedelta(minutes=5), NOW)
    assert stopped.result is OpsResult.problem and "5 minutes ago" in stopped.detail
    assert rules.worker(None, NOW).result is OpsResult.problem


def test_scanner() -> None:
    assert rules.scanner(False, None).result is OpsResult.skipped
    assert rules.scanner(True, None).result is OpsResult.ok
    assert rules.scanner(True, "ConnectionRefusedError").result is OpsResult.problem


def test_disk() -> None:
    assert rules.disk("d", "Files", 50 * GB, 100 * GB).result is OpsResult.ok
    assert rules.disk("d", "Files", 5 * GB, 100 * GB).result is OpsResult.problem  # under 10 %
    assert rules.disk("d", "Files", 1 * GB, 5 * GB).result is OpsResult.problem  # under 2 GB
    assert rules.disk("d", "Files", None, None).result is OpsResult.skipped


def test_memory_and_cpu() -> None:
    info = "MemTotal:       16000000 kB\nMemAvailable:    8000000 kB\n"
    assert rules.memory(info).result is OpsResult.ok
    low = "MemTotal:       16000000 kB\nMemAvailable:     100000 kB\n"
    assert rules.memory(low).result is OpsResult.problem
    assert rules.memory(None).result is OpsResult.skipped
    assert rules.cpu("0.50 1.20 1.00 1/200 3000", 4).result is OpsResult.ok
    assert rules.cpu("9.0 9.5 9.0 1/200 3000", 4).result is OpsResult.problem
    assert rules.cpu("junk", 4).result is OpsResult.skipped


def report(**over: object) -> str:
    base = {"at": "2026-11-25T02:30:00Z", "ok": True, "encrypted": True, "size_bytes": 10}
    return json.dumps(base | over)


def test_backup() -> None:
    assert rules.backup(report(), NOW).result is OpsResult.ok
    old = rules.backup(report(at="2026-11-23T02:30:00Z"), NOW)
    assert old.result is OpsResult.problem and "nightly cron" in old.detail
    failed = rules.backup(report(ok=False, step="database dump"), NOW)
    assert failed.result is OpsResult.problem and "database dump" in failed.detail
    plain = rules.backup(report(encrypted=False), NOW)
    assert plain.result is OpsResult.problem and "NOT encrypted" in plain.detail
    assert rules.backup(None, NOW).result is OpsResult.problem
    assert rules.backup("{not json", NOW).result is OpsResult.problem


def test_version_never_calls_home_by_itself() -> None:
    assert rules.version("0.1.0", "abc", None, None).detail.endswith("Update checks are off.")
    assert rules.version("0.1.0", None, "0.2.0", None).result is OpsResult.problem
    assert rules.version("0.2.0", None, "0.2.0", None).result is OpsResult.ok
    assert rules.version("0.1.0", None, None, "ConnectError").result is OpsResult.problem


def test_outbox() -> None:
    assert rules.outbox(0, None, NOW).result is OpsResult.ok
    assert rules.outbox(3, NOW - timedelta(minutes=1), NOW).result is OpsResult.ok
    assert rules.outbox(3, NOW - timedelta(hours=1), NOW).result is OpsResult.problem


def test_ai_jobs() -> None:
    assert rules.ai(0, None, 0, 0, NOW).result is OpsResult.ok
    found = rules.ai(4, NOW - timedelta(hours=1), 2, 0, NOW)
    assert found.result is OpsResult.problem and "Is the worker running?" in found.detail
    assert "2 failed in the last 24 hours" in found.detail
    # Waiting because Cevanos is paused is not the worker's fault.
    paused = rules.ai(4, NOW - timedelta(hours=1), 0, 1, NOW)
    assert paused.result is OpsResult.ok and "paused for 1 workspaces" in paused.detail


def test_cost() -> None:
    found = rules.parse_cost("45.50 usd")
    assert found == rules.Cost(Decimal("45.50"), "USD") and found.yearly == Decimal("546.00")
    assert rules.parse_cost("") is None
    with pytest.raises(ValueError, match="45 USD"):
        rules.parse_cost("forty five")
    assert rules.cost("3999 INR").detail == "3999 INR a month, 47988 a year."
    assert rules.cost("").result is OpsResult.skipped
    assert rules.cost("x").result is OpsResult.problem


def test_overall() -> None:
    ok = rules.Check("a", OpsResult.ok, "")
    skipped = rules.Check("b", OpsResult.skipped, "")
    bad = rules.Check("c", OpsResult.problem, "")
    assert rules.overall([ok, skipped]) is OpsResult.ok
    assert rules.overall([ok, bad]) is OpsResult.problem
