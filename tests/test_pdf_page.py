"""ingestion/pdf_page.py, and the endpoints in main.py that open a page of an uploaded PDF."""

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF

import main
from ingestion.pdf_page import NoSuchPage, _words, find_marks, page_image
from retrieval.store import MultiDocStore

BUDGET = str(Path(__file__).parent / "fixtures" / "quarterly_budget.pdf")


def _parts(text):
    """'a [b] c' as parts, with what is in brackets marked."""
    pieces = text.replace("]", "[").split("[")
    return [(piece, i % 2 == 1) for i, piece in enumerate(pieces) if piece]


@pytest.fixture()
def make_pdf(tmp_path):
    def _make(*lines, rotate=0):
        pdf = FPDF(unit="pt", format=(600, 800))
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        for x, y, text in lines:
            pdf.text(x, y, text)
        path = tmp_path / "made.pdf"
        pdf.output(str(path))
        if rotate:
            from pypdf import PdfReader, PdfWriter
            writer = PdfWriter()
            writer.add_page(PdfReader(str(path)).pages[0].rotate(rotate))
            writer.write(str(path))
        return str(path)
    return _make


def _spots(result):
    """The marks as (left, top) in points."""
    return [(round(x * result["width"]), round(y * result["height"])) for x, y, _, _ in result["marks"]]


def test_a_table_row_is_marked_in_its_own_row():
    result = find_marks(BUDGET, 1, _parts("Quarter=[Q2], Revenue=[135000], Costs=85000"))
    (x1, y1), (x2, y2) = _spots(result)
    assert abs(y1 - y2) <= 2 and x1 < x2
    assert (result["page"], result["pages"], result["has_text"]) == (1, 1, True)


def test_a_repeated_figure_is_marked_only_beside_the_words_it_belongs_to(make_pdf):
    path = make_pdf((50, 100, "Lunch"), (300, 100, "50"), (50, 200, "Dinner"), (300, 200, "50"))
    result = find_marks(path, 1, _parts("Meal=[Dinner], Limit=[50]"))
    assert [y for _, y in _spots(result)] == [pytest.approx(190, abs=6)] * 2


def test_a_figure_whose_place_is_not_certain_is_not_marked(make_pdf):
    path = make_pdf((50, 100, "50"), (50, 200, "50"))
    result = find_marks(path, 1, _parts("The limit is [50]"))
    assert result["marks"] == [] and result["has_text"]


def test_a_word_in_the_text_above_a_table_is_not_taken_for_its_heading():
    # "revenue" is in the sentence above the table and in the heading: either could be meant.
    assert find_marks(BUDGET, 1, _parts("Quarter=Q2, [Revenue]=135000"))["marks"] == []


def test_neighbouring_words_share_a_mark_and_a_new_line_starts_another(make_pdf):
    path = make_pdf((50, 100, "The penalty is two"), (50, 116, "percent a month"))
    result = find_marks(path, 1, _parts("The [penalty is two percent] a month"))
    assert len(result["marks"]) == 2


def test_the_words_between_two_marks_are_left_alone(make_pdf):
    path = make_pdf((50, 100, "renewal of contract"),)
    assert len(find_marks(path, 1, _parts("[renewal] of [contract]"))["marks"]) == 2


@pytest.mark.parametrize("rotate, corner", [(90, (0.8, 0.1)), (180, (0.8, 0.85)), (270, (0.1, 0.8))])
def test_marks_follow_a_turned_page(make_pdf, rotate, corner):
    result = find_marks(make_pdf((40, 60, "Penalty"), rotate=rotate), 1, _parts("[Penalty]"))
    (x, y, w, h), = result["marks"] if len(result["marks"]) == 1 else [_bounds(result["marks"])]
    assert x == pytest.approx(corner[0], abs=0.13) and y == pytest.approx(corner[1], abs=0.13)


def _bounds(marks):
    x0, y0 = min(m[0] for m in marks), min(m[1] for m in marks)
    return x0, y0, max(m[0] + m[2] for m in marks) - x0, max(m[1] + m[3] for m in marks) - y0


def test_a_word_divided_over_two_lines_is_one_word():
    assert [w.text for w in _words("reim-\nbursed on 2024-\n25, reim\ufffebursed")] == ["reimbursed", "on", "2024", "25", "reimbursed"]


def test_a_decimal_is_marked_whole_or_not_at_all(make_pdf):
    path = make_pdf((50, 100, "Rate 2.5 percent"), (50, 200, "Fee 2 percent"))
    (_, _, whole, _), = find_marks(path, 1, _parts("Rate [2.5] percent"))["marks"]
    (_, _, digit, _), = find_marks(path, 1, _parts("Fee [2] percent"))["marks"]
    assert whole > 2 * digit


def test_a_scan_has_no_text_to_mark(make_scanned_pdf, tmp_path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(make_scanned_pdf([["Total 500"]]))
    result = find_marks(str(path), 1, _parts("Total [500]"))
    assert result["marks"] == [] and not result["has_text"]


def test_page_image_is_a_picture_in_the_shape_of_the_page():
    from PIL import Image
    image = Image.open(io.BytesIO(page_image(BUDGET, 1)))
    size = find_marks(BUDGET, 1, [])
    assert image.width == 1600
    assert image.width / image.height == pytest.approx(size["width"] / size["height"], rel=0.01)


@pytest.mark.parametrize("number", [0, -1, 2])
def test_a_page_that_is_not_there(number):
    with pytest.raises(NoSuchPage):
        page_image(BUDGET, number)


# ── Over HTTP. No lifespan, so no database: only the store and the folder. ────

@pytest.fixture()
def client(monkeypatch, tmp_path):
    store = MultiDocStore()
    for file_id, file_type in (("f1", "pdf"), ("lost", "pdf"), ("t1", "txt"), ("bad", "pdf")):
        store.files[file_id] = {"file_id": file_id, "filename": f"a.{file_type}", "file_type": file_type}
    content = Path(BUDGET).read_bytes()
    (tmp_path / "f1.pdf").write_bytes(content)
    (tmp_path / "removed.pdf").write_bytes(content)
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "UPLOADED_DOCS_DIR", str(tmp_path))
    main.limiter.reset()
    return TestClient(main.app)


def test_a_page_and_its_marks_over_http(client):
    page = client.get("/files/f1/pages/1")
    assert page.status_code == 200 and page.headers["content-type"] == "image/png"
    marks = client.post("/files/f1/pages/1/marks", json={"parts": [{"text": "Q2", "mark": True}]})
    assert marks.status_code == 200 and len(marks.json()["marks"]) == 1


@pytest.mark.parametrize("file_id, number, status, says", [
    ("removed", 1, 404, "no longer in the library"),    # its upload is still on disk
    ("t1", 1, 404, "Only PDFs"),
    ("lost", 1, 404, "not kept"),
    ("f1", 9, 404, "no such page"),
    ("bad", 1, 422, "could not be drawn"),
])
def test_pages_that_cannot_be_opened(client, file_id, number, status, says):
    for reply in (client.get(f"/files/{file_id}/pages/{number}"),
                  client.post(f"/files/{file_id}/pages/{number}/marks", json={"parts": []})):
        assert reply.status_code == status and says in reply.json()["detail"]


def test_a_source_says_which_document_it_is_from_and_a_saved_turn_keeps_it():
    from chatbot.memory import _deserialize_entry, _serialize_entry
    from models.schemas import MemoryEntry, SourceRef
    chunk = {"text": "Q2", "score": 1.0, "metadata": {"filename": "a.pdf", "page": 1, "file_id": "f1"}}
    source, = main._build_sources([chunk])
    assert source["file_id"] == "f1"
    saved = _serialize_entry(MemoryEntry(query="q", answer="a", intent="qa", timestamp="", sources=[SourceRef(**source)]))
    assert _deserialize_entry(saved).sources[0].file_id == "f1"
    del saved["sources"][0]["file_id"]      # a turn saved before this existed
    assert _deserialize_entry(saved).sources[0].file_id is None
