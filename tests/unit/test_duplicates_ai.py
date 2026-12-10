"""Duplicates across languages (AI-native plan Feature 13): the pure rules."""

from uuid import uuid4

import pytest

from cedesk.helpdesk.domain import duplicates as rules


def facts(language: str | None, *, subject: str = "Refund for broken mixer",
          channel: str = "email", orders: frozenset[str] = frozenset()) -> rules.Facts:  # fmt: skip
    return rules.Facts(uuid4(), subject, None, channel, orders, language)


def test_only_a_pair_in_two_languages_below_the_bar_needs_the_ai() -> None:
    hi, en = facts("hi", subject="मिक्सर टूट गया, पैसे वापस चाहिए"), facts("en")
    match = rules.score(hi, en)
    assert match.score < rules.SUGGEST_AT  # Devanagari and Latin share no trigrams
    assert rules.needs_ai_check(hi, en, match)
    same = facts("en", subject="Refund for my broken mixer")
    assert not rules.needs_ai_check(en, same, rules.score(en, same))  # one language
    assert rules.needs_ai_check(facts(None), en, rules.score(facts(None), en))  # unknown
    assert not rules.needs_ai_check(facts("en-IN"), en, rules.score(facts("en-IN"), en))
    ordered = facts("hi", orders=frozenset({"8392"}), channel="chat")
    other = facts("en", orders=frozenset({"8392"}))
    assert not rules.needs_ai_check(ordered, other, rules.score(ordered, other))  # 3 already


def test_a_sure_answer_counts_3_and_is_suggested_on_its_own() -> None:
    hi, en = facts("hi", subject="मिक्सर"), facts("en")
    match = rules.score(hi, en)
    assert rules.pick([match]) == []
    check = rules.Check(True, 0.88, "both ask for a refund on the broken mixer", ("hi", "en"))
    found = rules.with_ai(match, check)
    assert found.score == match.score + 3 and found.by_ai and found.confidence == 0.88
    assert found.reasons[0] == ("same problem (AI, Hindi → English), 88%: both ask for a "
                                "refund on the broken mixer")  # fmt: skip
    assert rules.pick([found]) == [found]


@pytest.mark.parametrize(
    "check",
    [
        None,
        rules.Check(False, 0.95, None, ("hi", "en")),
        rules.Check(True, 0.74, None, ("hi", "en")),
    ],
)
def test_no_or_unsure_changes_nothing(check: rules.Check | None) -> None:
    match = rules.score(facts("hi"), facts("en"))
    assert rules.with_ai(match, check) == match


def test_what_is_sent_and_its_hash() -> None:
    long = "x" * 5000
    side = rules.side("Mixer", ["first", long], "hi")
    assert side == {"subject": "Mixer", "text": ("first\n\n" + long)[:2000], "language": "hi"}
    body = {"a": side, "b": rules.side("Mixer", ["first"], "en")}
    assert rules.input_hash(body) == rules.input_hash(dict(reversed(list(body.items()))))
    assert len(rules.input_hash(body)) == 64
    changed = {"a": rules.side("Mixer", ["first", "new message"], "hi"), "b": body["b"]}
    assert rules.input_hash(changed) != rules.input_hash(body)


def test_answers_are_checked() -> None:
    answer = {"same_problem": True, "confidence": 0.876, "reason": "  both\n refund ",
              "languages": ["hi", "en", "fr"]}  # fmt: skip
    found = rules.check_answer(answer)
    assert found == rules.Check(True, 0.88, "both refund", ("hi", "en"))
    assert rules.check_answer({"same_problem": False, "confidence": 1, "languages": ["<b>"]}) == (
        rules.Check(False, 1.0, None, (None, None))
    )
    for bad in ({"confidence": 0.9}, {"same_problem": "yes", "confidence": 0.9},
                {"same_problem": True}, {"same_problem": True, "confidence": 1.5},
                {"same_problem": True, "confidence": True}):  # fmt: skip
        with pytest.raises(ValueError):
            rules.check_answer(bad)


def test_the_merge_line() -> None:
    assert rules.merge_line(["hi", "en"], "hi") == (
        "Customer wrote in Hindi and English; replies in Hindi (newest)"
    )
    assert rules.language_name(None) == "unknown language"
    assert rules.language_name("pt-BR") == "Portuguese"
    assert rules.other_language("en-IN", "en") is False
    assert rules.other_language(None, None) is True
