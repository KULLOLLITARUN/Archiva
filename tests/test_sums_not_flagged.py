"""The output validator warned about every total the model added up, right or wrong."""

import pytest

from agents.reflection import reflect
from agents.validator import validate

STRONG = "openai/gpt-oss-120b"
CONTRACTS = (
    "Northwind Systems licences cost 42000 per year and support costs 8000 per year.\n"
    "Contoso Ltd licences cost 30000 per year and support costs 5000 per year.\n"
    "The audit takes place on 1 June 2027."
)
COST = "What is the total annual cost of the Northwind Systems contract, licences plus support?"
CHAIN = "Which vendor supplies Project Atlas, and what is that vendor's total annual contract cost including support?"
ATLAS = CONTRACTS + "\nNorthwind Systems supplies Project Atlas."


def _flagged(answer, question=COST, source=CONTRACTS):
    return validate(answer, [{"text": source}], question)["flagged"]


@pytest.mark.parametrize("question, answer", [
    # Replies saved from live tests in October and December 2026. All right, all flagged.
    (COST, "The Northwind Systems contract costs\u202f$42,000\u202ffor licences plus\u202f$8,000\u202ffor support each "
           "year, for a total annual cost of **$50,000**.  \n[Source: vendor_contracts.txt, page 1]"),
    (COST, "The total annual cost of the Northwind Systems contract is **$50,000** (licences $42,000 + support $8,000)."
           "  \n[Source: vendor_contracts.txt | Page 1]"),
    (CHAIN, "**Which vendor supplies Project Atlas?**\nNorthwind Systems supplies Project\u202fAtlas.  \n[Source: "
            "vendor_contracts.txt, page\u202f1]\n\n**What is the total annual contract cost including support of Northwind "
            "Systems?**\nThe total annual contract cost for Northwind Systems, including support, is **$50,000**.  \n"
            "[Source: vendor_contracts.txt, page 1]"),
])
def test_right_totals_from_live_tests_are_not_flagged(question, answer):
    assert reflect(question, answer, [{"text": ATLAS}], 0, STRONG, question)["valid"]
    assert not _flagged(answer, question, ATLAS)


@pytest.mark.parametrize("answer", [
    "The total annual cost of the Northwind Systems contract is $51,000.",
    "The total annual cost of the Northwind Systems contract is $51,000 (licences $42,000 + support $8,000).",
    "The total annual cost of the contract is $49,000 (licences $41,000 + support $8,000).",      # made-up number
    "The total annual cost of the Northwind Systems contract is $35,000.",                           # Contoso's
    "The total annual cost of the Northwind Systems contract is $85,000.",                           # everybody's
    "The total annual cost of the Northwind Systems contract is $72,000.",                           # licences of both
    "The total annual cost of the contract is $50,000.",                                             # of which contract?
    "The total annual cost of the Northwind Systems contract is 50,000%.",
])
def test_other_totals_are_still_flagged(answer):
    assert _flagged(answer)


@pytest.mark.parametrize("written, flagged", [
    ("$42,000", False), ("42000", False), ("$42,001", True), ("$4,200", True), ("42,00", True),
])
def test_a_thousands_comma_does_not_make_it_another_number(written, flagged):
    assert _flagged(f"Northwind Systems licences cost {written} per year.") is flagged


def test_a_list_without_spaces_is_not_read_as_one_number():
    assert not _flagged("Allowed widths include 200 pixels.", "Which widths?", "Allowed widths include 100,200,300 pixels.")


QUARTERS = "Quarter=Q1, Year=2023, Costs=80000\nQuarter=Q2, Year=2023, Costs=85000\nQuarter=Q3, Year=2024, Costs=90000\nQuarter=Q4, Year=2024, Costs=95000"


@pytest.mark.parametrize("answer, flagged", [
    ("Total costs: 80,000 + 85,000 + 90,000 + 95,000 = 350,000 over the quarters.", False),
    ("Quarter costs in 2023: 80,000 and 85,000, in 2024: 90,000 and 95,000. Total costs 350,000.", False),
    ("Total costs: 80,000 + 85,000 + 90,000 + 95,000 = 350,001 over the quarters.", True),
    ("Total quarter costs were 350,000 over the year.", True),       # nothing shows the whole table was read
])
def test_column_totals(answer, flagged):
    assert _flagged(answer, "What are the total costs over the quarters?", QUARTERS) is flagged


STATES = "State=Vermont, Births 2024=5039, Deaths 2024=6762, Moves 2024=511\nState=Ohio, Births 2024=126000, Deaths 2024=125000, Moves 2024=9"


@pytest.mark.parametrize("question, answer, flagged", [
    ("How many births and deaths did Vermont have in total in 2024?", "Vermont had 11,801 births and deaths in total in 2024.", False),
    ("How many births and deaths did Vermont have in total in 2024?", "Vermont had 5,550 births and deaths in total in 2024.", True),
    ("How many more deaths than births did Vermont have in 2024?", "Vermont had 11,801 more deaths than births in 2024.", True),
])
def test_the_total_of_two_columns_the_question_names(question, answer, flagged):
    assert _flagged(answer, question, STATES) is flagged


# ── One column of several rows (live test, 30 December 2026) ──────────────────

EQUIPMENT = "\n".join((
    "Equipment=Label printer, Location=Pune, India, Yearly cost=$1,240",
    "Equipment=Floor scanner, Location=Oslo, Norway, Yearly cost=$2,385",
    "Equipment=Pallet wrapper, Location=Rome, Italy, Yearly cost=$12,150",
))
TOGETHER = "What do the label printer and the floor scanner cost together per year?"


def _sum_flagged(question, total, source=EQUIPMENT):
    return _flagged(f"Together that is {total}. [Source: equipment.pdf, page 1]", question, source)


@pytest.mark.parametrize("question, total", [
    (TOGETHER, "$3,625"),
    ("What is the total yearly cost of the label printer and the floor scanner?", "$3,625"),
    ("What is the total annual cost of the floor scanner plus the label printer?", "$3,625"),
    ("How much do the label printer and the floor scanner cost in total?", "$3,625"),
    ("What do the label printer, the floor scanner and the pallet wrapper cost together?", "$15,775"),
])
def test_the_total_of_rows_the_question_names(question, total):
    assert not _sum_flagged(question, total)
    assert _sum_flagged(question, "$3,626")
    assert _sum_flagged(question, "$14,535")          # the wrong pair of rows


@pytest.mark.parametrize("question", [
    "What do the label printer and the floor scanner cost together per month?",
    "What do the label printer and the floor scanner cost together over 3 years?",
    "What do the label printer, the floor scanner and the coffee machine cost together?",
    "What do the coffee machine, the label printer and the floor scanner cost together?",
    "What do the label printer and the coffee machine and the floor scanner cost together?",
    "What do the label printer and the floor scanner cost together, including tax?",
    "What do the label printer and the floor scanner cost together with the coffee machine?",
    "What do the label printer and the floor scanner weigh together?",
    "What is the total difference in cost between the label printer and the floor scanner?",
    "How much do the label printer and the floor scanner cost?",
])
def test_a_total_that_may_mean_something_else_is_still_flagged(question):
    assert _sum_flagged(question, "$3,625")


@pytest.mark.parametrize("source", [
    EQUIPMENT + "\nEquipment=Label printer, Location=Lima, Peru, Yearly cost=$990",       # which printer?
    EQUIPMENT.replace("$2,385", "\u20ac2,385"),                                              # two currencies
    EQUIPMENT.replace("$2,385", "about 2,385"),
    EQUIPMENT.replace("Oslo, Norway, Yearly cost", "Oslo, Norway, Purchase cost"),        # two tables
])
def test_rows_that_cannot_be_added_are_still_flagged(source):
    assert _sum_flagged(TOGETHER, "$3,625", source)


def test_a_row_name_inside_another_is_not_that_row():
    births = "State=Virginia, Births=95000\nState=West Virginia, Births=17000\nState=Ohio, Births=126000"
    question = "How many births did West Virginia and Ohio have in total?"
    assert not _sum_flagged(question, "143,000", births)
    assert _sum_flagged(question, "221,000", births)          # Virginia and Ohio
    assert not _sum_flagged("How many births did Virginia and West Virginia have in total?", "112,000", births)


def test_two_columns_of_one_row_with_dollar_signs_and_commas():
    source = "Site=Pune, Country=India, Asia, Rent=$1,240, Power=$2,385\nSite=Oslo, Country=Norway, Rent=$9,000, Power=$8,000"
    question = "What are the rent and power of the Pune site in total?"
    assert not _sum_flagged(question, "$3,625", source)
    assert _sum_flagged(question, "$17,000", source)


def test_long_lines_are_read_quickly():
    import time
    from agents.table_lookup import asked_rows
    started = time.perf_counter()
    for line in ("a, " * 40000, "a=" * 40000, "a=1, " * 20000, " " * 60000, "a |" * 30000):
        asked_rows(TOGETHER, line)
    assert time.perf_counter() - started < 3
