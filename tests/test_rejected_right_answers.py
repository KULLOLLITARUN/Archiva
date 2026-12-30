"""Right answers that used to be rejected: differences, and "not" at the end of a line."""

import pytest

from agents.reflection import _has_contradiction, _join_wrapped_lines, reflect
from agents.validator import validate
from agents.worker import build_prompt

STRONG = "openai/gpt-oss-120b"
TOWN = "City of Rowan, 2024. Births registered: 5,210. Deaths registered: 4,385. Marriages: 1,120. Turnout was 62% and 48%."
MORE = "How many more births than deaths were registered in Rowan in 2024?"


def _check(answer, question=MORE, source=TOWN):
    chunks = [{"text": source}]
    accepted = reflect(question, answer, chunks, 0, STRONG, question)["valid"]
    return accepted, "ungrounded_numbers" in validate(answer, chunks, question)["reason"]


# ── Differences ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("answer", [
    "Rowan registered 825 more births than deaths in 2024 (5,210 births minus 4,385 deaths).",
    "Rowan registered 5,210 births and 4,385 deaths in 2024. That is **825** more births.",
    "- Births registered: 5,210\n- Deaths registered: 4,385\n- Difference: 5,210 - 4,385 = 825",
    "Turnout fell by 14 percentage points, from 62% to 48%, registered in Rowan.",
    "Turnout registered in Rowan fell by 14%, from 62 % to 48 %.",
])
def test_a_correct_difference_that_shows_its_numbers_is_accepted(answer):
    assert _check(answer) == (True, False)


@pytest.mark.parametrize("answer", [
    "Rowan registered 835 more births than deaths in 2024 (5,210 births minus 4,385 deaths).",   # wrong result
    "Rowan registered 825 more births than deaths in 2024.",                                     # numbers not shown
    "Rowan registered 825 more births than deaths (5,310 births minus 4,485 deaths).",           # made-up numbers
    "Rowan registered 815 more births than deaths (5,210 births minus 4,395 deaths).",           # one made up
    "Rowan registered 825% more births than deaths (5,210 births minus 4,385 deaths).",          # not a percentage
])
def test_any_other_difference_is_still_rejected(answer):
    assert _check(answer) == (False, True)


def test_the_two_numbers_must_be_close_to_the_result():
    source = "Counts: 5,210 and 4,385 and 11 and 12 and 13 and 14 and 15."
    answer = "Counts are 5,210 and 4,385 and 11 and 12 and 13 and 14 and 15, and also 825."
    assert _check(answer, "Which counts are there?", source) == (False, True)


def test_the_prompt_asks_for_the_numbers_behind_a_difference():
    for mode in ("normal", "strict"):
        assert "state both of those numbers" in build_prompt("q", "c", "qa", mode)


# ── "not" at the end of a line ────────────────────────────────────────────────

CHARGES = "Does a deallocated virtual machine incur compute charges?"
NO = "No. A deallocated virtual machine does not incur compute charges, but its disks are billed."


@pytest.mark.parametrize("no", ["does not\nincur", "does\nnot incur", "does not\r\n   incur", "doesn't\nincur"])
def test_a_line_break_does_not_hide_the_sources_own_not(no):
    source = f"A deallocated virtual machine {no} compute charges, but its disks are billed."
    assert reflect(CHARGES, NO, [{"text": source}], 0, STRONG)["reason"] == "passed_all_checks"


@pytest.mark.parametrize("source", [
    "A deallocated virtual machine will incur compute\ncharges until it is deleted.",
    "The fee does not\n\nincur compute charges for a deallocated virtual machine",      # new paragraph
    "Refund: no\nincur compute charges: yes, for a deallocated virtual machine",        # another field
    "Refund=no\nincur compute charges when deallocated",                                # a table row
    "Things we do not\n- incur compute charges for a deallocated virtual machine",      # a list item
])
def test_a_real_contradiction_is_still_caught(source):
    assert _has_contradiction("Does it incur charges?", "It does not incur charges.", source)


def test_only_wrapped_sentences_are_joined():
    text = "It does not\nincur fees.\nNext one\nState=a\nb=c\na) first\n\nlast"
    assert _join_wrapped_lines(text) == "It does not incur fees.\nNext one\nState=a\nb=c\na) first\n\nlast"
    assert _join_wrapped_lines("") == ""
