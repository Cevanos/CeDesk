"""The self-hosting control center (differentiator plan #10): one page that tells the
owner of a CeDesk server whether it is healthy, backed up and up to date. Pure rules: each
check turns what was read into `ok`, `problem` or `skipped`, with a line that says why.

- Off unless `CEDESK_OPS_ADMIN_WORKSPACE` names a workspace: only its Admins see the page,
  so customers of a hosted CeDesk never see server data.
- Nothing here calls home. "A newer version is out" is read only from a URL the owner
  sets (`CEDESK_OPS_UPDATE_URL`), off by default.
- The monthly cost is what the owner typed (`CEDESK_OPS_MONTHLY_COST`, e.g. "45 USD"),
  so it works on any host.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

WORKER_STALE = timedelta(minutes=2)
BACKUP_STALE = timedelta(hours=26)
DISK_LOW_SHARE = 0.10  # under 10 % free is a problem
DISK_LOW_BYTES = 2 * 1024**3  # ... or under 2 GB
MEMORY_LOW_SHARE = 0.05
OUTBOX_STALE = timedelta(minutes=15)
GB = 1024**3


class OpsResult(StrEnum):
    ok = "ok"
    problem = "problem"
    skipped = "skipped"


@dataclass(frozen=True)
class Check:
    name: str
    result: OpsResult
    detail: str
    data: Mapping[str, Any] | None = None


def _gb(n: float) -> str:
    return f"{n / GB:.1f} GB"


def _ago(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 120:
        return f"{minutes} minutes ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hours ago"
    return f"{hours // 24} days ago"


def database(head_in_db: str | None, head_in_code: str | None) -> Check:
    if head_in_db is None:
        return Check("database", OpsResult.problem, "The database has no migration version.")
    if head_in_code is not None and head_in_db != head_in_code:
        return Check(
            "database",
            OpsResult.problem,
            f"The database is at migration {head_in_db}, the code expects {head_in_code}. "
            "Run the migrations.",
            {"migration": head_in_db, "expected": head_in_code},
        )
    return Check(
        "database", OpsResult.ok, f"Answers; migration {head_in_db}.", {"migration": head_in_db}
    )


def worker(last_tick: datetime | None, now: datetime) -> Check:
    if last_tick is None:
        return Check("worker", OpsResult.problem, "The worker has never reported. Is it running?")
    age = now - last_tick
    if age > WORKER_STALE:
        return Check(
            "worker",
            OpsResult.problem,
            f"The worker last reported {_ago(age)}. Is it running?",
            {"last_tick": last_tick.isoformat()},
        )
    return Check(
        "worker",
        OpsResult.ok,
        f"Running; last reported {_ago(age)}.",
        {"last_tick": last_tick.isoformat()},
    )


def scanner(configured: bool, error: str | None) -> Check:
    if not configured:
        return Check("virus_scanner", OpsResult.skipped, "No virus scanner is set up.")
    if error is not None:
        return Check(
            "virus_scanner", OpsResult.problem, f"The virus scanner didn't answer: {error}"
        )
    return Check("virus_scanner", OpsResult.ok, "Answers.")


def disk(name: str, label: str, free: int | None, total: int | None) -> Check:
    if free is None or not total:
        return Check(name, OpsResult.skipped, f"{label}: not visible from the API.")
    share = free / total
    line = f"{label}: {_gb(free)} free of {_gb(total)} ({share:.0%})."
    data = {"free_bytes": free, "total_bytes": total}
    if share < DISK_LOW_SHARE or free < DISK_LOW_BYTES:
        return Check(name, OpsResult.problem, line + " Free some space.", data)
    return Check(name, OpsResult.ok, line, data)


def memory(meminfo: str | None) -> Check:
    """From /proc/meminfo (Linux)."""
    if not meminfo:
        return Check("memory", OpsResult.skipped, "Memory isn't readable on this system.")
    values = {k: int(v) * 1024 for k, v in re.findall(r"^(\w+):\s+(\d+) kB", meminfo, re.M)}
    total, free = values.get("MemTotal"), values.get("MemAvailable")
    if not total or free is None:
        return Check("memory", OpsResult.skipped, "Memory isn't readable on this system.")
    line = f"{_gb(free)} available of {_gb(total)}."
    data = {"available_bytes": free, "total_bytes": total}
    if free / total < MEMORY_LOW_SHARE:
        return Check("memory", OpsResult.problem, line + " The server is short of memory.", data)
    return Check("memory", OpsResult.ok, line, data)


def cpu(loadavg: str | None, cpus: int | None) -> Check:
    """From /proc/loadavg: the 5-minute load against the number of CPUs."""
    if not loadavg or not cpus:
        return Check("cpu", OpsResult.skipped, "CPU load isn't readable on this system.")
    try:
        load = float(loadavg.split()[1])
    except (IndexError, ValueError):
        return Check("cpu", OpsResult.skipped, "CPU load isn't readable on this system.")
    line = f"Load {load:.2f} on {cpus} CPUs (5 minutes)."
    data = {"load_5m": load, "cpus": cpus}
    if load > 2 * cpus:
        return Check("cpu", OpsResult.problem, line + " The server is overloaded.", data)
    return Check("cpu", OpsResult.ok, line, data)


def backup(raw: str | None, now: datetime) -> Check:
    """`deploy/backup.sh` writes last-backup.json on success and on failure."""
    if raw is None:
        return Check(
            "backup", OpsResult.problem, "No backup report found. Set up deploy/backup.sh in cron."
        )
    try:
        found = json.loads(raw)
        at = datetime.fromisoformat(str(found["at"]).replace("Z", "+00:00"))
        ok = found.get("ok") is True
    except (ValueError, KeyError, TypeError):
        return Check("backup", OpsResult.problem, "The backup report can't be read.")
    age = now - at
    encrypted = found.get("encrypted") is True
    data = {
        "at": at.isoformat(),
        "ok": ok,
        "encrypted": encrypted,
        "size_bytes": found.get("size_bytes"),
    }
    if not ok:
        step = str(found.get("step") or "unknown step")[:200]
        return Check(
            "backup", OpsResult.problem, f"The last backup ({_ago(age)}) failed at: {step}.", data
        )
    if age > BACKUP_STALE:
        return Check(
            "backup",
            OpsResult.problem,
            f"The last backup was {_ago(age)}. Check the nightly cron.",
            data,
        )
    if not encrypted:
        return Check(
            "backup",
            OpsResult.problem,
            f"Backed up {_ago(age)}, but NOT encrypted. Set BACKUP_GPG_RECIPIENT.",
            data,
        )
    return Check("backup", OpsResult.ok, f"Backed up {_ago(age)}, encrypted.", data)


def version(running: str, commit: str | None, latest: str | None, error: str | None) -> Check:
    data = {"running": running, "commit": commit or None, "latest": latest}
    line = f"CeDesk {running}" + (f" ({commit[:12]})" if commit else "") + "."
    if error is not None:
        return Check(
            "version", OpsResult.problem, line + f" The update check failed: {error}", data
        )
    if latest is None:
        return Check("version", OpsResult.ok, line + " Update checks are off.", data)
    if _parts(latest) > _parts(running):
        return Check("version", OpsResult.problem, line + f" Version {latest} is out.", data)
    return Check("version", OpsResult.ok, line + " Up to date.", data)


def _parts(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", v)[:3])


def outbox(waiting: int, oldest: datetime | None, now: datetime) -> Check:
    data = {"waiting": waiting, "oldest": oldest.isoformat() if oldest else None}
    if not waiting or oldest is None:
        return Check("outbox", OpsResult.ok, "Every event was delivered.", data)
    age = now - oldest
    line = f"{waiting} events waiting; the oldest from {_ago(age)}."
    if age > OUTBOX_STALE:
        return Check("outbox", OpsResult.problem, line + " Is the worker running?", data)
    return Check("outbox", OpsResult.ok, line, data)


AI_JOBS_STALE = timedelta(minutes=30)


def ai(queued: int, oldest: datetime | None, failed_day: int, paused: int, now: datetime) -> Check:
    """Background AI work (AI-native plan 3.2): waiting jobs, jobs that failed in the last
    24 hours, and workspaces whose Cevanos is paused (down or out of credits)."""
    data = {"queued": queued, "oldest": oldest.isoformat() if oldest else None,
            "failed_24h": failed_day, "paused_workspaces": paused}  # fmt: skip
    parts = [f"{queued} AI jobs waiting" if queued else "No AI jobs waiting"]
    if failed_day:
        parts.append(f"{failed_day} failed in the last 24 hours")
    if paused:
        parts.append(f"Cevanos paused for {paused} workspaces")
    line = "; ".join(parts) + "."
    if queued and oldest is not None and now - oldest > AI_JOBS_STALE and not paused:
        return Check("ai", OpsResult.problem, line + " Is the worker running?", data)
    return Check("ai", OpsResult.ok, line, data)


@dataclass(frozen=True)
class Cost:
    amount: Decimal
    currency: str

    @property
    def yearly(self) -> Decimal:
        return self.amount * 12


def parse_cost(value: str) -> Cost | None:
    """ "45 USD", "45.50 EUR", "3999 INR". Empty: None. Anything else raises ValueError."""
    text = value.strip()
    if not text:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d{1,2})?)\s*([A-Za-z]{3})", text)
    if not match:
        raise ValueError('CEDESK_OPS_MONTHLY_COST is an amount and a currency, e.g. "45 USD".')
    try:
        return Cost(Decimal(match.group(1)), match.group(2).upper())
    except InvalidOperation as exc:
        raise ValueError("CEDESK_OPS_MONTHLY_COST has a bad amount.") from exc


def cost(value: str) -> Check:
    try:
        found = parse_cost(value)
    except ValueError as exc:
        return Check("cost", OpsResult.problem, str(exc))
    if found is None:
        return Check(
            "cost", OpsResult.skipped, "Set CEDESK_OPS_MONTHLY_COST to see what this server costs."
        )
    data = {"monthly": str(found.amount), "yearly": str(found.yearly), "currency": found.currency}
    return Check(
        "cost",
        OpsResult.ok,
        f"{found.amount} {found.currency} a month, {found.yearly} a year.",
        data,
    )


def overall(checks: list[Check]) -> OpsResult:
    return OpsResult.problem if any(c.result is OpsResult.problem for c in checks) else OpsResult.ok
