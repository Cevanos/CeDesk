"""The import lifecycle decision (import plan Phase 2, L-1..L-9): every rule just before, at
and after its limit, and what the API shows."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from cedesk.helpdesk.domain import import_lifecycle as life
from cedesk.helpdesk.domain.import_lifecycle import Action, Policy, Reason, decide

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
P = Policy()
SEC = timedelta(seconds=1)
DAY = timedelta(days=1)


def conn(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "state": "connected",
        "credentials_sealed": b"sealed",
        "settings": {},
        "updated_at": NOW - 30 * DAY,
    }
    return base | over


def upload(state: str, last_part: datetime) -> dict[str, Any]:
    return {
        "mode": "export",
        "upload": {
            "state": state,
            "prefix": "imports/w/c/parts",
            "created_at": (last_part - DAY).isoformat(),
            "last_part_at": last_part.isoformat(),
        },
        "files": [],
    }


def run(state: str, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "state": state,
        "sync_on": False,
        "last_sync_at": None,
        "lease_until": None,
        "started_at": NOW - 200 * DAY,
        "finished_at": None,
    }
    return base | over


def at(c: dict[str, Any], runs: list[dict[str, Any]], when: datetime) -> life.Decision:
    return decide(c, runs, when, P)


# L-2: connected, never run


def test_unused_connection_closes_seven_days_after_its_last_change() -> None:
    c = conn(updated_at=NOW)
    due = NOW + 7 * DAY
    assert at(c, [], due - SEC) == life.Decision(Action.keep, Reason.unused, due)
    assert at(c, [], due) == life.Decision(Action.close, Reason.unused, due)
    assert at(c, [], due + DAY).action is Action.close


def test_a_csv_file_counts_as_something_stored() -> None:
    c = conn(credentials_sealed=None, settings={"file_key": "imports/w/x.csv"}, updated_at=NOW)
    assert at(c, [], NOW + 7 * DAY).reason is Reason.unused
    assert at(c, [], NOW + 7 * DAY).action is Action.close


def test_nothing_stored_or_closed_is_always_kept() -> None:
    assert at(conn(credentials_sealed=None), [], NOW + 999 * DAY) == life.KEEP
    assert at(conn(state="closed"), [], NOW + 999 * DAY) == life.KEEP


# L-3: upload never completed


def test_unfinished_upload_is_deleted_48_hours_after_its_last_part() -> None:
    last = NOW - 10 * DAY
    c = conn(credentials_sealed=None, settings=upload("receiving", last), updated_at=last - DAY)
    due = last + timedelta(hours=48)
    assert at(c, [], due - SEC) == life.Decision(Action.keep, Reason.upload_abandoned, due)
    assert at(c, [], due).action is Action.close
    assert at(c, [], due + SEC).reason is Reason.upload_abandoned


def test_a_part_arriving_moves_the_upload_date() -> None:
    old = conn(credentials_sealed=None, settings=upload("receiving", NOW - 3 * DAY))
    fresh = conn(credentials_sealed=None, settings=upload("receiving", NOW - timedelta(hours=1)))
    assert at(old, [], NOW).action is Action.close
    assert at(fresh, [], NOW).action is Action.keep


def test_a_completed_upload_never_run_follows_the_unused_rule() -> None:
    c = conn(credentials_sealed=None, settings=upload("complete", NOW), updated_at=NOW)
    d = at(c, [], NOW + 7 * DAY)
    assert (d.action, d.reason, d.due_at) == (Action.close, Reason.unused, NOW + 7 * DAY)
    assert at(c, [], NOW + 7 * DAY - SEC).action is Action.keep


# L-4: failed run


def test_failed_run_is_kept_fourteen_days_for_a_resume() -> None:
    failed = run("failed", finished_at=NOW)
    due = NOW + 14 * DAY
    assert at(conn(), [failed], due - SEC) == life.Decision(Action.keep, Reason.failed_expired, due)
    assert at(conn(), [failed], due).action is Action.close
    assert at(conn(), [failed], due + DAY).action is Action.close


def test_only_the_newest_run_counts() -> None:
    old_failed = run("failed", finished_at=NOW - 100 * DAY)
    new_failed = run("failed", finished_at=NOW - DAY)
    assert at(conn(), [new_failed, old_failed], NOW).action is Action.keep


# L-5 / L-9: a worker owns it


@pytest.mark.parametrize("state", ["queued", "running"])
def test_a_run_in_progress_is_never_touched(state: str) -> None:
    waiting = run(state, finished_at=None)  # e.g. paused on a rate limit for hours
    assert at(conn(updated_at=NOW - 999 * DAY), [waiting], NOW) == life.KEEP
    failed = run("failed", finished_at=NOW - 999 * DAY)
    assert at(conn(), [waiting, failed], NOW) == life.KEEP


def test_a_leased_run_is_never_touched() -> None:
    leased = run("failed", finished_at=NOW - 999 * DAY, lease_until=NOW + SEC)
    assert at(conn(), [leased], NOW) == life.KEEP
    expired = run("failed", finished_at=NOW - 999 * DAY, lease_until=NOW)
    assert at(conn(), [expired], NOW).action is Action.close


# L-6: sync


def syncing(finished: datetime, looked: datetime | None) -> dict[str, Any]:
    return run("done", sync_on=True, finished_at=finished, last_sync_at=looked)


def test_a_sync_failing_for_seven_days_is_stopped() -> None:
    looked = NOW - 3 * DAY
    s = syncing(NOW - 10 * DAY, looked)
    due = looked + 7 * DAY
    before = at(conn(), [s], due - SEC)
    assert before.action is Action.keep and before.due_at == NOW + 80 * DAY  # shows the max
    d = at(conn(), [s], due)
    assert (d.action, d.reason, d.due_at) == (Action.close, Reason.sync_stale, due)


def test_a_sync_that_never_looked_counts_from_the_end_of_the_import() -> None:
    s = syncing(NOW, None)
    assert at(conn(), [s], NOW + 7 * DAY - SEC).action is Action.keep
    assert at(conn(), [s], NOW + 7 * DAY).reason is Reason.sync_stale


def test_a_healthy_sync_is_warned_at_60_days_and_stopped_at_90() -> None:
    started = NOW

    def healthy(when: datetime) -> life.Decision:
        return at(conn(), [syncing(started, when - timedelta(hours=1))], when)

    warn, stop = started + 60 * DAY, started + 90 * DAY
    assert healthy(warn - SEC).action is Action.keep
    assert healthy(warn - SEC).warn_at == warn
    assert healthy(warn).action is Action.warn
    assert healthy(stop - SEC) == life.Decision(Action.warn, Reason.sync_max, stop, warn)
    assert healthy(stop) == life.Decision(Action.close, Reason.sync_max, stop, warn)


def test_each_extension_moves_the_warning_and_the_maximum_thirty_days() -> None:
    started = NOW
    two = conn(settings={"lifecycle": {"sync_extensions": 2}})
    when = started + 140 * DAY
    s = syncing(started, when - timedelta(hours=1))
    d = decide(two, [s], when, P)
    assert d.due_at == started + 150 * DAY and d.warn_at == started + 120 * DAY
    assert d.action is Action.warn
    assert decide(two, [s], started + 150 * DAY, P).action is Action.close


def test_a_syncing_run_wins_over_a_newer_failed_one() -> None:
    s = syncing(NOW - DAY, NOW - DAY)
    failed = run("failed", finished_at=NOW - 100 * DAY, started_at=NOW)
    d = at(conn(), [failed, s], NOW)
    assert (d.action, d.reason, d.due_at) == (Action.keep, Reason.sync_max, NOW + 89 * DAY)


# L-1 / L-8: finished one-time run, something still stored


def test_a_finished_run_without_sync_closes_at_once() -> None:
    done = run("done", finished_at=NOW - DAY)
    d = at(conn(), [done], NOW)
    assert (d.action, d.reason, d.due_at) == (Action.close, Reason.finished, NOW - DAY)


# Policy, extensions and what the API shows


def test_policy_refuses_a_warning_after_the_maximum() -> None:
    with pytest.raises(ValueError, match="warning"):
        Policy(sync_warn=90 * DAY, sync_max=90 * DAY)
    with pytest.raises(ValueError, match="positive"):
        Policy(unused=timedelta(0))


@pytest.mark.parametrize(
    ("settings", "count"),
    [({}, 0), ({"lifecycle": {"sync_extensions": 3}}, 3),
     ({"lifecycle": {"sync_extensions": "3"}}, 0), ({"lifecycle": {"sync_extensions": -1}}, 0)],
)  # fmt: skip
def test_extensions_read_only_a_whole_count(settings: dict[str, Any], count: int) -> None:
    assert life.extensions(settings) == count


def test_shown_dates_say_which_thing_is_kept() -> None:
    keyed = life.shown(conn(updated_at=NOW), [], NOW, P)
    assert keyed.credentials_stored and keyed.credentials_until == NOW + 7 * DAY
    assert keyed.files_until is None
    files = life.shown(conn(credentials_sealed=None, settings=upload("receiving", NOW)), [], NOW, P)
    assert not files.credentials_stored and files.credentials_until is None
    assert files.files_until == NOW + timedelta(hours=48)
    closed = life.shown(conn(state="closed"), [], NOW, P)
    assert closed == life.Shown(False, None, None, None, 0)
    running = life.shown(conn(), [run("running")], NOW, P)
    assert running.credentials_stored and running.credentials_until is None
