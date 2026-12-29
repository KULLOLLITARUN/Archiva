"""Tests for the table code in ingestion/docling_reader.py. Docling itself is not
needed: a stand-in cell has the few fields of Docling's TableCell that are used."""

from dataclasses import dataclass

from ingestion.docling_reader import add_margins, add_table, add_text, lead_in, table_lines, texts_by_page


@dataclass
class Cell:
    text: str
    start_row_offset_idx: int
    start_col_offset_idx: int
    column_header: bool = False
    col_span: int = 1


def _grid(rows, heading_rows=1):
    return [[Cell(t, r, c, column_header=r < heading_rows) for c, t in enumerate(row)] for r, row in enumerate(rows)]


def test_the_column_names_are_given_once_and_each_row_is_one_line():
    assert table_lines(_grid([["Quarter", "Costs"], ["Q1", "80,000"], ["Q2", "85,000"]])) == (
        "Quarter | Costs", ["Q1 | 80,000", "Q2 | 85,000"])


def test_a_value_without_a_column_heading_is_kept():
    # The quick reading drops these, and with them the name of every row.
    assert table_lines(_grid([["", "2024"], ["Rent", "$12,200"]])) == ("- | 2024", ["Rent | $12,200"])


def test_an_empty_cell_keeps_its_place_and_an_empty_row_is_left_out():
    assert table_lines(_grid([["Item", "Cost"], ["Desk", ""], ["", ""], ["Lamp", "40"]])) == (
        "Item | Cost", ["Desk | -", "Lamp | 40"])


def test_two_rows_of_headings_are_joined_and_a_shared_one_is_written_once():
    wide = Cell("2024", 0, 1, column_header=True, col_span=2)
    grid = [[Cell("", 0, 0, True), wide, wide],
            [Cell("Team", 1, 0, True), Cell("Plan", 1, 1, True), Cell("Actual", 1, 2, True)],
            [Cell("Ops", 2, 0), Cell("5", 2, 1), Cell("7", 2, 2)]]
    assert table_lines(grid) == ("Team | 2024 Plan | Actual", ["Ops | 5 | 7"])


def test_a_value_over_two_columns_does_not_move_the_next_one():
    wide = Cell("closed", 1, 0, col_span=2)
    grid = [_grid([["Mon", "Tue", "Wed"]])[0], [wide, wide, Cell("open", 1, 2)]]
    assert table_lines(grid) == ("Mon | Tue | Wed", ["closed | - | open"])


def test_a_row_that_is_one_merged_cell_is_a_sub_heading():
    merged = Cell("Transportation", 1, 0, col_span=2)
    grid = [_grid([["Item", "Cost"]])[0], [merged, merged], [Cell("Taxi", 2, 0), Cell("30", 2, 1)]]
    assert table_lines(grid) == ("Item | Cost", ["Transportation", "Taxi | 30"])


def test_a_table_with_no_headings_or_only_headings_keeps_its_values():
    assert table_lines(_grid([["Name", "Asha"], ["Team", "Ops"]], heading_rows=0)) == ("", ["Name | Asha", "Team | Ops"])
    assert table_lines(_grid([["Name", "Asha"]], heading_rows=1)) == ("", ["Name | Asha"])
    assert table_lines([]) == ("", [])


def test_line_breaks_inside_a_cell_do_not_break_the_row():
    assert table_lines(_grid([["Item\nname", "Cost"], ["Desk\nlamp", "40"]])) == ("Item name | Cost", ["Desk lamp | 40"])


def test_dot_leaders_are_removed_but_numbers_are_not():
    grid = _grid([["Quarter . . . . . .", "Share"], ["First . . . . . . .", ". . . . . 12.5%"], ["Version 1.2.3", "..."]])
    assert table_lines(grid) == ("Quarter | Share", ["First | 12.5%", "Version 1.2.3 | ..."])


# ── what a table without a caption is called ──────────────────────────────────

def test_a_table_is_introduced_by_the_text_right_above_it():
    assert lead_in("Trucks\nand Vans") == "Trucks and Vans"
    # A real one: "A-8." is not the end of a sentence.
    assert lead_in("Appendix A-8. Amounts for 2025") == "Appendix A-8. Amounts for 2025"
    assert lead_in("He drives to work. " * 12 + "The results are shown in the following table.") == (
        "The results are shown in the following table.")


def test_a_long_sentence_does_not_introduce_a_table():
    assert lead_in("word " * 60) == ""
    assert lead_in("") == ""


def test_a_stray_mark_does_not_name_a_table():
    entries = []
    add_text(entries, 3, "Trucks and Vans")
    add_text(entries, 3, ".")
    assert lead_in(entries[-1]["text"]) == "Trucks and Vans"
    assert lead_in("(a)") == lead_in(". .") == ""


def test_a_heading_moves_to_the_table_it_names():
    # Left in the text, it came first in a search for the table, without the numbers.
    entries = []
    add_text(entries, 58, "Amounts for 2022")
    add_table(entries, 58, "", "Over | First year", ["56,000 | 1"])
    assert entries == [{"page": 58, "kind": "table", "title": "Amounts for 2022", "columns": "Over | First year",
                        "text": "56,000 | 1"}]


def test_only_the_heading_moves():
    entries = []
    add_text(entries, 58, "See the tables below.")
    add_text(entries, 58, "Amounts for 2022")
    add_table(entries, 58, "", "Over", ["56,000"])
    add_table(entries, 58, "Table 2. Limits", "Over", ["57,000"])
    assert [(e["kind"], e.get("title"), e["text"]) for e in entries] == [
        ("text", None, "See the tables below."),
        ("table", "Amounts for 2022", "56,000"), ("table", "Table 2. Limits", "57,000")]


def test_a_sentence_from_a_long_paragraph_is_copied_not_moved():
    paragraph = "He drives to work. " * 12 + "The results are shown in the following table."
    entries = []
    add_text(entries, 5, paragraph)
    add_table(entries, 5, "", "a", ["1"])
    assert entries[0]["text"] == paragraph and entries[1]["title"] == "The results are shown in the following table."


def test_page_footers_join_the_text_of_their_page():
    entries = [{"page": 1, "kind": "text", "text": "one"}, {"page": 1, "kind": "table", "title": "", "text": "a=1"},
               {"page": 3, "kind": "text", "text": "three"}]
    assert add_margins(entries, [{"page": 1, "text": "Page 1"}, {"page": 2, "text": "Page 2"}]) == [
        {"page": 1, "kind": "text", "text": "one\n\nPage 1"}, entries[1],
        {"page": 2, "kind": "text", "text": "Page 2"}, entries[2]]


def test_a_table_takes_no_name_from_another_page_or_from_before_another_table():
    entries = []
    add_text(entries, 1, "Amounts for 2022")
    add_table(entries, 2, "", "a", ["1"])
    add_table(entries, 2, "", "b", ["2"])
    assert [e.get("title") for e in entries] == [None, "", ""]


# ── a paragraph that runs over a page break ───────────────────────────────────

@dataclass
class Place:
    page_no: int
    charspan: tuple


def test_a_paragraph_over_two_pages_is_split_so_each_part_cites_its_own_page():
    first, second = "The limit is raised", "to 40 days in April."
    places = [Place(4, (0, len(first))), Place(5, (len(first) + 1, len(first) + 1 + len(second)))]
    assert texts_by_page(f"{first} {second}", places) == [(4, first), (5, second)]


def test_text_on_one_page_is_not_split():
    # Two columns of one page also give two places.
    text = "left column right column"
    assert texts_by_page(text, [Place(4, (0, 11)), Place(4, (12, 24))]) == [(4, text)]


def test_positions_that_do_not_cover_the_text_leave_it_whole():
    assert texts_by_page("some words", [Place(4, (0, 0)), Place(5, (0, 0))]) == [(4, "some words")]
