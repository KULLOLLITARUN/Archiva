"""Tests for agents/evidence.py — the passage shown next to an answer has to
contain what the answer states, not the first characters of the matched chunk."""

import re
import time

import pytest

from agents.evidence import EXCERPT_LIMIT_CHARS, EXCERPT_TARGET_CHARS, supporting_excerpt

INVOICE = "\n".join([
    "HARBOUR TOOLS LTD",
    "Manufacturing and supply of precision press tools and room components",
    "Unit 12, Quay 40, Tel: 01632 960123, Web: www.example.com",
    "Customer Detail Invoice No. INV-7081-27 Invoice Date 14-May-2026",
    "M/S Northgate Engineering Challan No 58 Challan Date 14-May-2026",
    "Address Business Park 7, E-Way Bill No. 60217745",
    "No. Name of Product Qty Rate Taxable Value Total",
    "1 Folding Work Stands 1 1,845.00 1,845.00 332.10 2,177.10",
    "2 Adjustable Spanner 1 1,065.00 1,065.00 191.70 1,256.70",
    "Total 2 2,910.00 523.80 3,433.80",
    "Bank Details Total Amount After Tax 3,434.00",
    "Name Eastern Bank",
    "Branch Surrey Certified that the particulars given above are true and correct.",
    "Acc. Number 9900112233 For Harbour Tools",
    "IFSC EAST072K",
    "UPI ID pay@eastern",
    "Terms and Conditions: no signature required on this document.",
    "Goods once sold will not be taken back. Delivery Ex-Premises.",
    "Customer Signature",
    "Authorised Signatory",
    "Thank you for shopping with us!",
])


def pieces(excerpt):
    return [p for p in (part.strip() for part in excerpt.split("…")) if p]


# ── What the answer states is in it ───────────────────────────────────────────

@pytest.mark.parametrize("answer, stated", [
    ("- **Bank Account Number:** 9900112233\n- **IFSC Code:** EAST072K", ["9900112233", "EAST072K"]),
    ("The bank is Eastern Bank and the UPI ID is pay@eastern.", ["Eastern Bank", "pay@eastern"]),
    ("The total after tax is 3,434.00.", ["3,434.00"]),
    # Written differently from the document: no separators, no decimals.
    ("The total after tax is 3434.", ["3,434.00"]),
    # As models write it: non-breaking hyphens and a narrow no-break space.
    ("The customer on invoice INV\u20117081\u201127 is **M/S\u202fNorthgate Engineering**.", ["INV-7081-27", "M/S Northgate Engineering"]),
    ("The invoice is dated 14 May 2026.", ["14-May-2026"]),
])
def test_contains_what_the_answer_states(answer, stated):
    excerpt = supporting_excerpt(INVOICE, answer + " [Source: invoice.pdf, page 1]")
    assert [s for s in stated if s not in excerpt] == []
    assert len(excerpt) < len(INVOICE) / 2


def test_the_first_200_characters_of_the_chunk_did_not():
    # What the panel used to show for the same question.
    assert "9900112233" not in INVOICE[:200]


def test_every_figure_of_a_long_answer_is_shown():
    rows = [f"Step {i} takes {i * 7 + 100} minutes on host-{i:02d}." for i in range(1, 13)]
    section = "\n".join(f"{row}\nNothing about it needs to be written down here." for row in rows)
    excerpt = supporting_excerpt(section, " ".join(rows))
    assert [i for i in range(1, 13) if f"host-{i:02d}" not in excerpt] == []


def test_prose_shows_the_sentence_the_answer_paraphrases():
    section = (
        "Recurrent networks read a sequence from left to right, one word after the other. "
        "They were the standard choice for translation until a few years ago. "
        "Unlike recurrent networks, the computations at each time step are independent of all the other steps "
        "and therefore can be performed in parallel. "
        "This chapter first introduces the notation that is used in the rest of the book. "
        "Readers who already know linear algebra may skip the appendix and go on to the exercises. "
        "Solutions to the exercises are printed at the back, with hints for the harder ones."
    )
    excerpt = supporting_excerpt(section, "Each step is independent of the other steps, so the computations run in parallel.")
    assert "independent of all the other steps and therefore can be performed in parallel." in excerpt
    assert "linear algebra" not in excerpt


# ── It reads as text from the document ────────────────────────────────────────

def test_a_short_section_is_shown_whole():
    section = "The Northwind contract renews on 15 March 2027.\nThe audit is on 1 June 2027."
    assert supporting_excerpt(section, "It renews on 15 March 2027.") == section


def test_every_piece_is_copied_exactly_and_gaps_are_marked():
    excerpt = supporting_excerpt(INVOICE, "Invoice INV-7081-27 totals 3,434.00, paid to pay@eastern.")
    assert all(piece in INVOICE for piece in pieces(excerpt))
    assert excerpt.startswith("… ") and excerpt.endswith(" …")


def test_no_gap_is_marked_where_nothing_was_left_out():
    start = supporting_excerpt(INVOICE, "The seller is HARBOUR TOOLS, a supplier of precision press tools.")
    end = supporting_excerpt(INVOICE, "It is signed by an Authorised Signatory and says thank you for shopping.")
    assert start.startswith("HARBOUR TOOLS LTD") and start.endswith(" …")
    assert end.startswith("… ") and end.endswith("shopping with us!")


def test_a_wrapped_line_is_not_taken_for_the_end_of_a_sentence():
    section = "Introduction to the topic of this chapter.\n" * 12 + (
        "If the deposit is paid late, a surcharge of 45 euros is added to the\nnext monthly statement and "
        "shown on a separate\nline.\n") + "Closing remarks for this chapter follow.\n" * 6
    excerpt = supporting_excerpt(section, "The surcharge is 45 euros.")
    assert "If the deposit is paid late" in excerpt and "shown on a separate\nline." in excerpt


def test_an_abbreviation_is_not_the_end_of_a_sentence():
    section = "Filler text that says nothing at all here. " * 12 + "As Fig. 10.2 shows, the valve opens at 85 bar. " + "More filler. " * 20
    assert "As Fig. 10.2 shows, the valve opens at 85 bar." in supporting_excerpt(section, "The valve opens at 85 bar.")


def test_table_rows_stay_whole_even_in_lower_case():
    rows = [f"product=Widget {i}, price={i * 11 + 1000}, stock={i}" for i in range(1, 40)]
    excerpt = supporting_excerpt("\n".join(rows), "Widget 27 costs 1297.")
    assert rows[26] in excerpt
    assert all(line in rows for piece in pieces(excerpt) for line in piece.splitlines())


def test_a_lone_everyday_word_does_not_earn_a_line():
    # "Customer Signature" shares only "customer" with the answer.
    excerpt = supporting_excerpt(INVOICE, "The customer on invoice INV-7081-27 is M/S Northgate Engineering.")
    assert "Customer Signature" not in excerpt


# ── What doesn't count as stated ──────────────────────────────────────────────

def test_the_cited_file_name_is_not_a_fact():
    section = "The manual is kept as guide-2024.pdf on the shared drive.\n" + "Nothing to see on this line.\n" * 20 + "The pump runs at 60 Hz in every plant we operate."
    excerpt = supporting_excerpt(section, "The pump runs at 60 Hz. [Source: guide-2024.pdf, page 3]")
    assert "60 Hz" in excerpt and "guide-2024.pdf" not in excerpt


def test_a_part_that_was_not_found_does_not_steer_it():
    section = "Penalty clauses are listed in annex 9 of the handbook.\n" + "Nothing to see on this line.\n" * 20 + "The contract renews on 15 March 2027."
    excerpt = supporting_excerpt(section, "It renews on 15 March 2027. The penalty is not found in the document.")
    assert "15 March 2027" in excerpt and "annex 9" not in excerpt


# ── Limits ────────────────────────────────────────────────────────────────────

def test_length_is_limited():
    section = "\n".join(f"Reading {i}: sensor-{i:03d} reported {i * 13} units at gate {i}." for i in range(1, 90))
    many = supporting_excerpt(section, " ".join(f"sensor-{i:03d}" for i in range(1, 90)))
    marks = 3 * many.count("…")
    assert EXCERPT_TARGET_CHARS < len(many) <= EXCERPT_LIMIT_CHARS + marks


@pytest.mark.parametrize("matched, expected", [
    ("Line 20 of the section says little.", "Line 20 of the section"),
    ("Line 59 of the section says little.", "Line 59 of the section"),   # near the end
    ("text that is not in the section", "Line 0 of the section"),
    ("", "Line 0 of the section"),
])
def test_nothing_in_common_shows_the_part_search_found(matched, expected):
    section = "\n".join(f"Line {i} of the section says little." for i in range(60))
    excerpt = supporting_excerpt(section, "Zebras!", matched)
    assert expected in excerpt
    assert EXCERPT_TARGET_CHARS / 2 < len(excerpt) <= EXCERPT_TARGET_CHARS + 4


@pytest.mark.parametrize("section", ["x" * 5000, "7" * 5000, "a." * 2500, "a-" * 2500, "." * 5000, "\n" * 5000, "a\n" * 2500, "1," * 2500, "é" * 5000])
def test_odd_text_is_handled_quickly(section):
    started = time.perf_counter()
    for answer in ("x" * 3000, "a 7 1", "The value is 12.", ""):
        assert len(supporting_excerpt(section, answer, section[:300])) <= EXCERPT_LIMIT_CHARS + 4
    assert time.perf_counter() - started < 2


def test_no_words_are_split():
    section = " ".join(f"word{i}" for i in range(900))
    excerpt = supporting_excerpt(section, "It mentions word512 and word513.")
    assert "word512 word513" in excerpt
    assert set(re.findall(r"\w+", excerpt)) <= set(section.split())
