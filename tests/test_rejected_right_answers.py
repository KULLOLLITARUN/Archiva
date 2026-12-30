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


# ── Differences without the numbers behind them ───────────────────────────────
# Rows copied from the public Census table in eval/public_docs/state_population.csv.

STATES = """State=Vermont, Population 2020=642977, Population 2023=648708, Population 2024=648493, Births 2024=5039, Deaths 2024=6762
State=Virginia, Population 2020=8637193, Population 2023=8734685, Population 2024=8811195, Births 2024=94123, Deaths 2024=79502
State=West Virginia, Population 2020=1791646, Population 2023=1770495, Population 2024=1769979, Births 2024=16680, Deaths 2024=24524"""
VERMONT = "How many more deaths than births did Vermont have in 2024?"
WEST = "By how much did the population of West Virginia fall from 2020 to 2024?"


@pytest.mark.parametrize("question, answer", [
    # Both replies are from the live test of 30 December 2026. Both were right and rejected or flagged.
    (VERMONT, "Vermont had 1,723 more deaths than births in 2024. [Source: state_population.csv, Page\u202f1]"),
    (WEST, "The population fell by\u202f21,667\u202fpeople (1791646\u202fin\u202f2020\u202fminus\u202f1769979"
           "\u202fin\u202f2024)\u202f[Source: state_population.csv, page 1]."),
    (WEST, "The population of West Virginia fell by 21,667 from 2020 to 2024."),
])
def test_the_difference_the_question_asks_for_is_accepted(question, answer):
    chunks = [{"text": STATES}, {"text": STATES}]       # the same section, found twice
    assert reflect(question, answer, chunks, 0, STRONG, question)["valid"]
    assert not validate(answer, chunks, question)["flagged"]


@pytest.mark.parametrize("question, answer", [
    (VERMONT, "Vermont had 1,724 more deaths than births in 2024."),
    (VERMONT, "Vermont had 7,844 more deaths than births in 2024."),                     # West Virginia's
    (VERMONT, "Vermont had 1,723% more deaths than births in 2024."),
    (WEST, "The population of West Virginia fell by 174,002 from 2020 to 2024."),        # Virginia's
    (WEST, "The population of West Virginia fell by 516 from 2020 to 2024."),            # 2023 to 2024
    ("How many births and deaths did Vermont have?", "Vermont had 1,723 of them, births and deaths."),       # no year
    ("Did Vermont or Virginia have more births in 2024?", "Virginia had 89,084 more births than Vermont."),  # two rows
    ("Vermont's deaths, births and population 2020 in 2024?", "Vermont: 1,723 deaths and births."),          # over two columns
])
def test_any_other_difference_from_the_table_is_still_rejected(question, answer):
    assert _check(answer, question, STATES) == (False, True)


def test_two_tables_with_different_values_for_the_row_are_not_guessed_between():
    other = STATES.replace("Deaths 2024=6762", "Deaths 2024=6800")
    assert _check("Vermont had 1,723 more deaths than births in 2024.", VERMONT, STATES + "\n" + other) == (False, True)
