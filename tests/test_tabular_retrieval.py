"""
Tests for structured/tabular retrieval: table-shaped content detection
(ingestion/chunker.py), table rendering (ingestion/parser.py), and the
real pypdf/pdfplumber/python-docx extraction paths against small real
fixture files in tests/fixtures/.

Design being tested: a table becomes ONE parent (up to PARENT_CHUNK_SIZE)
so any child chunk matched by search still expands back to the FULL table
via parent_text — see ingestion/chunker.py's chunk_page() docstring.
"""

import csv
import io
import sys
from pathlib import Path

import pytest

from ingestion.chunker import chunk_document, chunk_page, is_table_text
from ingestion.parser import _render_table_rows, parse_csv, parse_docx, parse_pdf

FIXTURES_DIR = Path(__file__).parent / "fixtures"

TABLE_TEXT = (
    "Quarter=Q1, Revenue=120000, Costs=80000\n"
    "Quarter=Q2, Revenue=135000, Costs=85000\n"
    "Quarter=Q3, Revenue=150000, Costs=90000\n"
    "Quarter=Q4, Revenue=160000, Costs=95000"
)

PROSE_TEXT = (
    "The roadmap targets Q3 2026 for the mobile app launch, with European "
    "expansion following in Q4 once GDPR compliance review is complete."
)


# ── is_table_text() ─────────────────────────────────────────────────────────────

def test_is_table_text_detects_key_value_rows():
    assert is_table_text(TABLE_TEXT) is True


def test_is_table_text_rejects_prose():
    assert is_table_text(PROSE_TEXT) is False


def test_is_table_text_rejects_prose_containing_equals_signs():
    # "x=y" appearing incidentally in prose must not trigger table
    # detection — needs the comma-separated multi-field row shape.
    text = "The formula is speed = distance / time, which is a basic identity."
    assert is_table_text(text) is False


def test_is_table_text_requires_majority_of_lines_to_match():
    mixed = "Introduction paragraph with no structure at all.\n" + TABLE_TEXT
    # 1 prose line + 4 table lines = 80% table lines, above the 0.6 threshold.
    assert is_table_text(mixed) is True

    mostly_prose = "\n".join(["Just a sentence with no equals signs."] * 4) + "\nQuarter=Q1, Revenue=1"
    assert is_table_text(mostly_prose) is False


def test_is_table_text_empty_string_is_false():
    assert is_table_text("") is False


# ── _render_table_rows() ─────────────────────────────────────────────────────────

def test_render_table_rows_uses_header_as_field_names():
    rows = [
        ["Quarter", "Revenue", "Costs"],
        ["Q1", "120000", "80000"],
        ["Q2", "135000", "85000"],
    ]
    text = _render_table_rows(rows)
    assert text == "Quarter=Q1, Revenue=120000, Costs=80000\nQuarter=Q2, Revenue=135000, Costs=85000"


def test_render_table_rows_skips_empty_cells():
    rows = [["Quarter", "Notes"], ["Q1", ""]]
    text = _render_table_rows(rows)
    assert text == "Quarter=Q1"


def test_render_table_rows_handles_none_cells():
    rows = [["Quarter", "Notes"], ["Q1", None]]
    text = _render_table_rows(rows)
    assert text == "Quarter=Q1"


def test_render_table_rows_returns_empty_for_header_only():
    assert _render_table_rows([["Quarter", "Revenue"]]) == ""


def test_render_table_rows_returns_empty_for_no_rows():
    assert _render_table_rows([]) == ""


# ── chunk_page() routes table-shaped text through the row-aware path ───────────

def test_chunk_page_keeps_whole_table_as_one_parent():
    chunks = chunk_page(TABLE_TEXT, page_num=1, file_id="f1", filename="budget.csv", file_type="csv")

    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk["metadata"]["section"] == "Page 1 | Table"
    # All four rows present in both the child text and parent_text -
    # the table wasn't fragmented into scattered row chunks.
    for q in ("Q1", "Q2", "Q3", "Q4"):
        assert f"Quarter={q}" in chunk["text"]
        assert f"Quarter={q}" in chunk["metadata"]["parent_text"]


def test_chunk_page_prose_is_unaffected_by_table_routing():
    chunks = chunk_page(PROSE_TEXT, page_num=1, file_id="f1", filename="doc.txt", file_type="txt")
    assert len(chunks) == 1
    assert chunks[0]["metadata"]["section"] == "Page 1"  # not "| Table"


# ── chunk_document() disambiguates chunk_ids across repeated page numbers ──────

def test_chunk_document_disambiguates_repeated_page_numbers():
    # Simulates parse_pdf()'s output for a page with both prose and a table.
    pages = [
        {"page": 1, "text": PROSE_TEXT},
        {"page": 1, "text": TABLE_TEXT},
    ]
    chunks = chunk_document(pages=pages, file_id="f1", filename="budget.pdf", file_type="pdf")

    chunk_ids = [c["chunk_id"] for c in chunks]
    assert len(chunk_ids) == len(set(chunk_ids)), f"duplicate chunk_ids: {chunk_ids}"

    sections = {c["metadata"]["section"] for c in chunks}
    assert "Page 1" in sections
    assert "Page 1 | Table" in sections


def test_chunk_document_three_way_repeat_stays_unique():
    pages = [
        {"page": 1, "text": PROSE_TEXT},
        {"page": 1, "text": TABLE_TEXT},
        {"page": 1, "text": "Quarter=Q5, Revenue=1, Costs=1"},
    ]
    chunks = chunk_document(pages=pages, file_id="f1", filename="budget.pdf", file_type="pdf")
    chunk_ids = [c["chunk_id"] for c in chunks]
    assert len(chunk_ids) == len(set(chunk_ids))


# ── Real-file extraction (pypdf/pdfplumber, python-docx) ────────────────────────

def test_parse_pdf_extracts_both_prose_and_structured_table():
    content = (FIXTURES_DIR / "quarterly_budget.pdf").read_bytes()
    pages = list(parse_pdf(content, "quarterly_budget.pdf"))

    assert len(pages) == 2
    prose_page, table_page = pages
    assert "finance department" in prose_page["text"]
    assert is_table_text(table_page["text"])
    for q in ("Q1", "Q2", "Q3", "Q4"):
        assert f"Quarter={q}" in table_page["text"]


def test_parse_pdf_table_survives_full_chunking_as_one_unit():
    content = (FIXTURES_DIR / "quarterly_budget.pdf").read_bytes()
    pages = parse_pdf(content, "quarterly_budget.pdf")
    chunks = chunk_document(pages=pages, file_id="f1", filename="quarterly_budget.pdf", file_type="pdf")

    table_chunks = [c for c in chunks if c["metadata"]["section"].endswith("| Table")]
    assert len(table_chunks) == 1
    for q in ("Q1", "Q2", "Q3", "Q4"):
        assert f"Quarter={q}" in table_chunks[0]["text"]


def test_parse_docx_extracts_both_prose_and_structured_table():
    content = (FIXTURES_DIR / "quarterly_budget.docx").read_bytes()
    pages = parse_docx(content, "quarterly_budget.docx")

    assert len(pages) == 2
    prose_page, table_page = pages
    assert "finance department" in prose_page["text"]
    assert is_table_text(table_page["text"])
    for q in ("Q1", "Q2", "Q3", "Q4"):
        assert f"Quarter={q}" in table_page["text"]


# ── Graceful degradation when pdfplumber is unavailable/fails ──────────────────

def test_parse_pdf_still_works_if_pdfplumber_import_fails(monkeypatch):
    import sys
    # Setting a module to None in sys.modules makes the import system raise
    # ImportError for it — targeted at "pdfplumber" only, unlike patching
    # __import__ globally which risks intercepting unrelated imports too.
    monkeypatch.setitem(sys.modules, "pdfplumber", None)

    content = (FIXTURES_DIR / "quarterly_budget.pdf").read_bytes()
    pages = list(parse_pdf(content, "quarterly_budget.pdf"))

    # No table entry, but plain-text extraction still works fine.
    assert len(pages) == 1
    assert "finance department" in pages[0]["text"]


# ── tables marked by the reader (Docling) ─────────────────────────────────────

MARKED = "City=Delhi, India, Limit=$12,200\nCity=Pune, India, Limit=$9,400"


def test_a_marked_table_is_a_table_whatever_its_values_look_like():
    assert not is_table_text(MARKED)      # the shape alone misses it: commas in the values
    [chunk] = chunk_document([{"page": 3, "text": MARKED, "kind": "table"}], "f1", "a.pdf", "pdf")
    assert chunk["text"] == MARKED and chunk["metadata"]["section"] == "Page 3 | Table"


def test_a_marked_table_of_dated_rows_is_not_taken_for_a_log():
    rows = "\n".join(f"2026-01-{d:02d} 10:00:00, ERROR count={d}" for d in range(1, 9))
    chunks = chunk_document([{"page": 1, "text": rows, "kind": "table"}], "f1", "a.pdf", "pdf")
    assert {c["metadata"]["section"] for c in chunks} == {"Page 1 | Table"}


def test_marked_text_is_never_a_table():
    text = "a=1, b=2\nc=3, d=4"
    assert is_table_text(text)
    [chunk] = chunk_document([{"page": 1, "text": text, "kind": "text"}], "f1", "a.pdf", "pdf")
    assert chunk["metadata"]["section"] == "Page 1"


# ── rows whose values contain commas, line breaks or nothing ──────────────────

@pytest.mark.parametrize("row", [
    "City=Delhi, Limit=$12,200", "City=Delhi, Limit=1,234,567.50", "City=Delhi, Limit=1,00,000",
])
def test_commas_inside_numbers_do_not_hide_a_table_row(row):
    assert is_table_text(row)


@pytest.mark.parametrize("line", ["It cost 12,200, and x=5", "x=5, about 1,200 of them", "x=1,200"])
def test_a_number_with_a_comma_does_not_make_prose_a_table(line):
    assert not is_table_text(line)


HEADER = ["Item", "Place", "Limit\n(USD)"]
AWKWARD = [["Desk\nlamp", "Pune, India", "$1,200"], ["Chair", "Oslo", ""], ["Shelf", "Rome, Italy", "$12,300"]]


def _docx(rows):
    from docx import Document
    document = Document()
    table = document.add_table(len(rows), len(rows[0]))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    out = io.BytesIO()
    document.save(out)
    return parse_docx(out.getvalue(), "t.docx")


def _csv(rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return parse_csv(out.getvalue().encode(), "t.csv")


def _pdf(rows, monkeypatch):
    # Only the table finder is faked: the text and everything after it are real.
    page = type("Page", (), {"extract_tables": lambda self: [rows]})()
    fake = type("Pdf", (), {"pages": [page], "close": lambda self: None})()
    monkeypatch.setitem(sys.modules, "pdfplumber", type("M", (), {"open": staticmethod(lambda f: fake)}))
    return list(parse_pdf((FIXTURES_DIR / "quarterly_budget.pdf").read_bytes(), "t.pdf"))


@pytest.mark.parametrize("kind", ["pdf", "docx", "csv"])
def test_every_row_stays_on_its_own_line(monkeypatch, kind):
    rows = [HEADER] + AWKWARD
    pages = {"pdf": lambda: _pdf(rows, monkeypatch), "docx": lambda: _docx(rows), "csv": lambda: _csv(rows)}[kind]()
    [chunk] = [c for c in chunk_document(pages, "f1", f"t.{kind}", kind)
               if c["metadata"]["section"] == "Page 1 | Table"]
    lines = chunk["text"].splitlines()
    assert lines[0] == "Item=Desk lamp, Place=Pune, India, Limit (USD)=$1,200"
    assert [line.split(",")[0] for line in lines] == ["Item=Desk lamp", "Item=Chair", "Item=Shelf"]


def test_an_exported_log_still_uses_the_log_chunker():
    rows = [["Time", "Level"]] + [[f"2026-01-{d:02d} 10:00:00", "ERROR"] for d in range(1, 9)]
    chunks = chunk_document(_csv(rows), "f1", "t.csv", "csv")
    assert {c["metadata"]["section"] for c in chunks} == {"Page 1"}
