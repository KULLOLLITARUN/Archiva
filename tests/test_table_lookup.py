"""Tests for agents/table_lookup.py — a value copied from the wrong table or row."""

import pytest

from agents.reflection import reflect
from agents.table_lookup import confirmed_by_row, numbers_from_another_row, numbers_from_another_year
from agents.validator import validate

# Rows copied from the public IRS Publication 463, Appendix A.
_TITLE = "Appendix A-{}. Inclusion Amounts for Passenger Automobiles First Leased in {}"
_ROWS = {
    2020: ["56,000 | 57,000 | 15 | 32 | 49 | 58 | 68", "70,000 | 72,000 | 50 | 110 | 163 | 197 | 227",
           "72,000 | 74,000 | 55 | 121 | 179 | 215 | 249", "74,000 | 76,000 | 60 | 131 | 195 | 235 | 271"],
    2021: ["56,000 | 57,000 | 2 | 4 | 6 | 7 | 8", "70,000 | 72,000 | 7 | 14 | 22 | 26 | 30",
           "72,000 | 74,000 | 7 | 16 | 24 | 29 | 33", "74,000 | 76,000 | 8 | 18 | 26 | 31 | 36"],
    2022: ["56,000 | 57,000 | 1 | 1 | 1 | 2 | 2", "70,000 | 72,000 | 19 | 40 | 61 | 72 | 83",
           "72,000 | 74,000 | 21 | 46 | 68 | 82 | 95", "74,000 | 76,000 | 24 | 51 | 77 | 91 | 106"],
}
_FOOTNOTE = "1 For the last tax year of the lease, use the dollar amount for the preceding year."


def _table(year, sep=" | "):
    rows = "\n".join(_ROWS[year]).replace(" | ", sep)
    return f"{_TITLE.format(year - 2017, year)}\nOver | Not over | 1st | 2nd | 3rd | 4th | 5th and later\n{rows}\n\n{_FOOTNOTE}"


PAGES = [_table(2020), _table(2021) + "\n\n" + _table(2022)]
QUESTION = "What is the third tax year inclusion amount for a car worth $73,000 that was first leased in 2020?"
ANSWER = "In the 2020 table, row $72,000 to $74,000, the 3rd year amount for a car first leased in 2020 is ${}."


def _reason(answer, question=QUESTION, pages=PAGES, model="openai/gpt-oss-20b", rewritten=None):
    return reflect(rewritten or question, answer, [{"text": p} for p in pages], 0, model, question)


def test_the_right_years_value_passes():
    assert _reason(ANSWER.format(179))["reason"] == "passed_all_checks"


@pytest.mark.parametrize("sep", [" | ", " "])      # Docling's rows, and the quick reading's
def test_a_value_only_another_year_has_is_flagged(sep):
    pages = [_table(2020, sep), _table(2021, sep) + "\n\n" + _table(2022, sep)]
    assert numbers_from_another_year(QUESTION, ANSWER.format(82), pages) == {"82"}


def test_it_is_retried_with_the_strong_model_and_never_accepted():
    for model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b"):
        decision = _reason(ANSWER.format(82), model=model)
        assert (decision["decision"], decision["reason"]) == ("retry_model", "wrong_year_table")
        assert decision["valid"] is False and decision["failure_type"] == "HALLUCINATION"


def test_naming_the_wrong_table_openly_does_not_excuse_it():
    answer = "In the 2022 table, row $72,000 to $74,000, the 3rd year inclusion amount is $82."
    assert _reason(answer)["reason"] == "wrong_year_table"


def test_the_right_table_was_not_retrieved():
    assert _reason(ANSWER.format(82), pages=PAGES[1:])["reason"] == "wrong_year_table"


def test_the_users_year_counts_not_a_rewrites():
    rewritten = "2022 lease car $73,000 third tax year inclusion amount"
    assert _reason(ANSWER.format(179), rewritten=rewritten)["reason"] == "passed_all_checks"


@pytest.mark.parametrize("question", [
    "What is the third year inclusion amount for a car worth $73,000?",       # no year
    "How do the 2020 and 2022 amounts differ for a car worth $73,000?",       # both years
])
def test_silent_when_the_question_does_not_single_out_a_year(question):
    assert numbers_from_another_year(question, "The amounts are $179 and $82.", PAGES) == set()


def test_silent_when_the_number_is_also_in_the_text():
    pages = PAGES + ["The filing fee is $82 for every car."]
    assert numbers_from_another_year(QUESTION, ANSWER.format(82), pages) == set()


def test_text_after_a_table_does_not_belong_to_its_year():
    pages = [PAGES[0], _table(2021), _table(2022) + "\nThe mileage rate is 70 cents."]
    assert numbers_from_another_year(QUESTION, "The mileage rate is 70 cents.", pages) == set()


def test_positions_are_not_values():
    answer = "Page 82, Appendix A-29, year 7, the 24th row: $179 for a car first leased in 2020."
    assert numbers_from_another_year(QUESTION, answer, PAGES) == set()


def test_one_table_with_a_year_in_its_title_is_not_split_by_year():
    assert numbers_from_another_year(QUESTION, "The amount is $82.", [_table(2022)]) == set()


def test_a_table_with_one_row_per_year_is_left_alone():
    table = "Depreciation limits by year placed in service\n2020 | 18,100 | 16,100\n2021 | 18,200 | 16,400"
    assert numbers_from_another_year("What is the limit for 2020?", "It is $16,400.", [table]) == set()


# ── The right row ─────────────────────────────────────────────────────────────

# The 2020 table's rows from 55,000 to 76,000, unbroken as in the guide.
_FULL_2020 = [
    "55,000 | 56,000 | 12 | 27 | 41 | 48 | 57", "56,000 | 57,000 | 15 | 32 | 49 | 58 | 68",
    "57,000 | 58,000 | 17 | 38 | 56 | 68 | 79", "58,000 | 59,000 | 19 | 44 | 64 | 77 | 90",
    "59,000 | 60,000 | 22 | 49 | 72 | 87 | 100", "60,000 | 62,000 | 26 | 56 | 84 | 102 | 117",
    "62,000 | 64,000 | 30 | 68 | 99 | 121 | 139", "64,000 | 66,000 | 35 | 78 | 116 | 139 | 161",
    "66,000 | 68,000 | 40 | 89 | 131 | 159 | 183", "68,000 | 70,000 | 45 | 99 | 148 | 177 | 205",
    "70,000 | 72,000 | 50 | 110 | 163 | 197 | 227", "72,000 | 74,000 | 55 | 121 | 179 | 215 | 249",
    "74,000 | 76,000 | 60 | 131 | 195 | 235 | 271",
]


def _full(sep=" | "):
    return [_TITLE.format(3, 2020) + "\n" + "\n".join(_FULL_2020).replace(" | ", sep) + "\n\n" + _FOOTNOTE] + PAGES[1:]


@pytest.mark.parametrize("sep", [" | ", " "])
def test_the_live_tests_wrong_answer_is_flagged(sep):
    # 29 December 2026: $68, from the 2022 table. The year check can't object,
    # because 2020 has a 68 too, but not in this car's row.
    assert numbers_from_another_year(QUESTION, ANSWER.format(68), _full(sep)) == set()
    assert numbers_from_another_row(QUESTION, ANSWER.format(68), _full(sep)) == {"68"}
    assert _reason(ANSWER.format(179), pages=_full(sep))["reason"] == "passed_all_checks"


def test_a_wrong_row_is_retried_with_the_strong_model_and_never_accepted():
    for model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b"):
        decision = _reason(ANSWER.format(68), pages=_full(), model=model)
        assert (decision["decision"], decision["reason"]) == ("retry_model", "wrong_table_row")
        assert decision["valid"] is False and decision["failure_type"] == "HALLUCINATION"


def test_known_limit_a_wrong_column_of_the_right_row_is_not_caught():
    assert numbers_from_another_row(QUESTION, ANSWER.format(121), _full()) == set()


def test_an_amount_on_the_edge_may_use_either_row():
    question = QUESTION.replace("73,000", "72,000")
    for value in (163, 179):
        assert numbers_from_another_row(question, ANSWER.format(value), _full()) == set()
    assert numbers_from_another_row(question, ANSWER.format(195), _full()) == {"195"}


@pytest.mark.parametrize("question", [
    "What is the third year amount for a car first leased in 2020?",             # no amount
    "What is the third year amount for a $150,000 car first leased in 2020?",    # in no row
])
def test_silent_when_no_row_is_singled_out(question):
    assert numbers_from_another_row(question, "The amount is $195.", _full()) == set()


def test_two_amounts_may_use_both_rows():
    question = "Third year amounts for a $73,000 and a $75,000 car first leased in 2020?"
    assert numbers_from_another_row(question, "They are $179 and $195.", _full()) == set()


def test_a_table_without_a_year_is_checked_too():
    table = "Discounts\n0 | 100 | 1.5%\n100 | 200 | 2.5%\n200 | 300 | 4%"
    assert numbers_from_another_row("What discount does an order of 150 get?", "It gets 4%.", [table]) == {"4"}
    assert numbers_from_another_row("What discount does an order of 150 get?", "It gets 2.5%.", [table]) == set()


def test_asking_the_other_way_round_is_not_flagged():
    table = "Money off by score\n0 | 40 | 10\n40 | 80 | 50\n80 | 100 | 70"
    assert numbers_from_another_row("What score do I need to get 50 off?", "Between 40 and 80.", [table]) == set()
    table = "Money off by score\n0 | 40 | 10\n40 | 60 | 20\n60 | 100 | 50"
    assert numbers_from_another_row("What score do I need to get 50 off?", "Between 60 and 100.", [table]) == set()


def test_rows_that_are_not_ranges_are_left_alone():
    table = "Sales by shop\n10 | 90 | 5\n20 | 70 | 6\n30 | 80 | 7"
    assert numbers_from_another_row("What did shop 20 sell?", "It sold 6, or 7 with returns.", [table]) == set()


def test_a_footnote_mark_glued_to_a_figure_is_not_part_of_it():
    table = "Amounts\n80,000 85,000 78 172\n85,000 90,000 90 198\n90,000 100,0002 102 225"
    assert numbers_from_another_row("What applies to a $500,000 car?", "It is $198.", [table]) == set()


# ── Bare numbers ──────────────────────────────────────────────────────────────

_CITE = " [Source: Travel, Gift, and Car Expenses.pdf, page 57]"


@pytest.mark.parametrize("answer", ["$179." + _CITE, "**$179**" + _CITE, "$179"])
def test_a_bare_number_from_the_right_row_is_accepted(answer):
    # "$102" and "$434" were right and thrown away in the live test of 30 December 2026.
    decision = _reason(answer, pages=_full())
    assert decision["reason"] == "passed_all_checks" and decision["confidence"] == 1.0
    assert not validate(answer, [{"text": p} for p in _full()], QUESTION)["flagged"]


@pytest.mark.parametrize("value", [68, 82, 195, 73000, 999])    # other row, other year, other row, the question's, made up
def test_any_other_bare_number_is_still_rejected(value):
    answer = f"${value}." + _CITE
    assert _reason(answer, pages=_full())["valid"] is False
    assert validate(answer, [{"text": p} for p in _full()], QUESTION)["flagged"]


def test_a_bare_number_needs_the_right_years_table():
    assert _reason("$82." + _CITE, pages=PAGES[1:])["valid"] is False
    no_year = "What is the third year amount for a car worth $73,000?"
    assert not confirmed_by_row(no_year, "$179", _full())                        # which year's table?
    two_years = "Third year amount for a $73,000 car leased in 2020 or 2022?"
    assert not confirmed_by_row(two_years, "$179", _full())


def test_a_bare_number_from_a_table_without_ranges_is_not_confirmed():
    table = "Limits by year\n2020 | 18,100 | 16,100\n2021 | 18,200 | 16,400"
    assert _reason("$16,100." + _CITE, "What is the second year limit for 2020?", [table])["valid"] is False


def test_a_bare_number_from_a_table_without_a_year():
    table = "Discounts\n0 | 100 | 1.5%\n100 | 200 | 2.5%\n200 | 300 | 4%"
    question = "What discount does an order of 150 get?"
    assert _reason("2.5%", question, [table])["valid"] is True
    assert _reason("4%", question, [table])["valid"] is False
