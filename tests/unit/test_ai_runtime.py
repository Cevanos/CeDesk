"""How AI work runs (AI-native plan 3.2, 3.7): Cevanos's health, job retries, Cevanos's
`meta`, and the daily cap. Pure rules (domain/ai_runtime.py)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from cedesk.helpdesk.domain import ai_runtime as rules
from cedesk.helpdesk.domain.ai_runtime import Health, HealthRow

NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


def test_three_failures_within_five_minutes_make_it_down() -> None:
    row = rules.OK
    for i in range(2):
        row = rules.after_failure(row, NOW + timedelta(minutes=i), "Cevanos answered 503")
        assert row.health is Health.ok
    row = rules.after_failure(row, NOW + timedelta(minutes=2), "Cevanos answered 503")
    assert row.health is Health.down and row.reason == "Cevanos answered 503"
    assert row.next_probe_at == NOW + timedelta(minutes=3)
    # Down stays down whatever else fails, until a probe answers.
    assert rules.after_failure(row, NOW + timedelta(minutes=3), "x") == row
    assert rules.after_success() == rules.OK


def test_failures_spread_out_do_not() -> None:
    row = rules.OK
    for i in range(5):
        row = rules.after_failure(row, NOW + timedelta(minutes=6 * i), "slow")
    assert row.health is Health.ok and row.failures == 1


def test_probes_wait_a_minute_or_fifteen_for_credits() -> None:
    down = HealthRow(Health.down, 3, NOW, NOW, "x")
    assert rules.after_failed_probe(down, NOW, "still").next_probe_at == NOW + timedelta(minutes=1)
    out = rules.after_credits_exhausted(NOW, "Cevanos answered 402")
    assert out.health is Health.credits_exhausted
    assert out.next_probe_at == NOW + timedelta(minutes=15)
    assert rules.after_failed_probe(out, NOW, "none").next_probe_at == NOW + timedelta(minutes=15)


def test_jobs_retry_after_1_5_and_15_minutes_then_stop() -> None:
    waits = [rules.retry_at(n, NOW) for n in (1, 2, 3, 4)]
    assert waits == [NOW + timedelta(minutes=1), NOW + timedelta(minutes=5),
                     NOW + timedelta(minutes=15), None]  # fmt: skip


def test_meta_is_read_when_cevanos_sends_it() -> None:
    raw = {"data": {}, "meta": {"credits_used": "2.5", "credits_remaining": 97,
                                "request_id": "req_9"}}  # fmt: skip
    assert rules.meta_of(raw) == rules.Meta(Decimal("2.5"), Decimal(97), "req_9")
    assert rules.meta_of({"data": {}}) == rules.Meta()
    assert rules.meta_of(None) == rules.Meta()
    odd = rules.meta_of({"meta": {"credits_used": -1, "credits_remaining": True,
                                  "request_id": 5}})  # fmt: skip
    assert odd == rules.Meta()
    assert rules.meta_of({"meta": {"credits_used": "NaN"}}).credits_used is None
    assert rules.credits_of_me({"data": {"credits_remaining": 0}}) == Decimal(0)
    assert rules.credits_of_me({"data": {}}) is None


def test_the_daily_cap_resets_at_midnight_utc() -> None:
    assert rules.today(NOW).isoformat() == "2026-11-27"
    assert rules.resets_in(NOW) == 14 * 3600
    assert rules.over_cap(200, 200) and not rules.over_cap(199, 200)
    assert rules.over_cap(0, 0)  # a cap of 0: no AI calls


def test_error_lines_are_short_and_on_one_line() -> None:
    line = rules.short("a\nb  " + "x" * 400)
    assert "\n" not in line and len(line) == rules.ERROR_MAX
