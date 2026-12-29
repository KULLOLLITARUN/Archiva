"""
ingestion/pdf_page.py - a page of an uploaded PDF as a picture, and where on it
the words of a cited passage are.

The positions are worked out when somebody opens the page, from the PDF itself.
Nothing is stored for it, so it works for every PDF whose upload was kept,
whichever parser read it.

A passage is not a copy of its page: a table row is written "Quarter=Q2,
Costs=85000", parts are left out, and a figure can stand on the page five times.
So a word is marked only when its place is certain (see _places). A missing mark
is better than a mark on the wrong figure.
"""

import ctypes
import io
import re
import threading
from collections import defaultdict
from difflib import SequenceMatcher
from typing import Dict, List, NamedTuple, Tuple

# PDFium must not be used by two threads at once, not even on different files.
# ingestion/ocr.py takes this lock too.
PDFIUM_LOCK = threading.Lock()

_IMAGE_WIDTH = 1600        # sharp at the 860 px the page is shown at, on most screens
_IMAGE_MAX_HEIGHT = 5000   # a till receipt can be a very long page
_NEAR_WORDS = 40           # how far a match may be from a certain one to be confirmed by it
_DRIFT_WORDS = 12          # ... and how many words may be missing or extra in between,
_SHORT_DRIFT_WORDS = 2     # for a match of one or two words: "revenue" is in the text above a table too

_WORD_RE = re.compile(r"\d+(?:[.,]\d+)+|[^\W_]+")      # "2.5" and "135,000" are one word
# A word divided at the end of a line. PDFium reports that hyphen as U+FFFE or U+0002.
_DIVIDED_RE = re.compile(r"[-\u00ad]\s*\n\s*|[\ufffe\x02]\s*")


class NoSuchPage(Exception):
    """The PDF has no page with that number."""


class _Word(NamedTuple):
    text: str
    start: int
    end: int


def _words(text: str) -> List[_Word]:
    """The words of *text* in lower case, with a divided word as one."""
    words: List[_Word] = []
    for m in _WORD_RE.finditer(text):
        last = words[-1] if words else None
        if last and last.text[-1].isalpha() and m.group()[0].isalpha() and _DIVIDED_RE.fullmatch(text, last.end, m.start()):
            words[-1] = _Word(last.text + m.group().lower(), last.start, m.end())
        else:
            words.append(_Word(m.group().lower(), m.start(), m.end()))
    return words


def _places(passage: List[str], lines: List[int], page: List[str], same_row) -> Dict[int, int]:
    """
    Where each word of the passage is on the page, as {passage index: page index},
    leaving out every word whose place is not certain.

    *lines* is the line of the passage each word is on; *same_row(a, b)* says
    whether two words of the page stand beside each other. Certain means one of:
      - the word, or the run of words it is in, is on the page only once
      - it is in step with words already placed
      - it is beside a placed word of the same line, and only one such word is
    """
    where = defaultdict(list)
    for i, word in enumerate(page):
        where[word].append(i)

    def is_unique(at: int, size: int) -> bool:
        run = page[at:at + size]
        return sum(page[i:i + size] == run for i in where[run[0]]) == 1

    placed: Dict[int, int] = {}
    blocks = [b for b in SequenceMatcher(None, passage, page, autojunk=False).get_matching_blocks() if b.size]
    unsure = []
    for a, b, size in sorted(blocks, key=lambda block: -block.size):
        if is_unique(b, size):
            placed.update((a + k, b + k) for k in range(size))
        else:
            unsure.append((a, b, size))
    for a, b, size in unsure:
        near = min(placed, key=lambda i: abs(i - a), default=None)
        if near is not None and abs(near - a) <= _NEAR_WORDS and abs((b - placed[near]) - (a - near)) <= (
                _DRIFT_WORDS if size > 2 else _SHORT_DRIFT_WORDS):
            placed.update((a + k, b + k) for k in range(size))

    # The passage can be in another order than the page (tables, columns).
    for i, word in enumerate(passage):
        if i not in placed and len(where[word]) == 1:
            placed[i] = where[word][0]
    for order, step in ((range(len(passage)), 1), (reversed(range(len(passage))), -1)):
        for i in order:
            beside = placed.get(i - step)
            if i not in placed and beside is not None and lines[i] == lines[i - step] \
                    and 0 <= beside + step < len(page) and page[beside + step] == passage[i]:
                placed[i] = beside + step

    on_line = defaultdict(list)
    for i, at in placed.items():
        on_line[lines[i]].append(at)
    for i, word in enumerate(passage):
        if i not in placed:
            beside = [at for at in where[word] if any(same_row(at, other) for other in on_line[lines[i]])]
            if len(beside) == 1:
                placed[i] = beside[0]
    return placed


def _join(boxes: List[Tuple[float, float, float, float]]) -> List[List[float]]:
    """The boxes of neighbouring characters as one box per line of text."""
    joined: List[List[float]] = []
    for x0, y0, x1, y1 in boxes:
        last = joined[-1] if joined else None
        height = y1 - y0
        if last and last[1] <= (y0 + y1) / 2 <= last[3] and -height <= x0 - last[2] <= 1.5 * height:
            last[:] = [min(last[0], x0), min(last[1], y0), max(last[2], x1), max(last[3], y1)]
        else:
            joined.append([x0, y0, x1, y1])
    return joined


def _open_page(pdf, number: int):
    if not 1 <= number <= len(pdf):
        raise NoSuchPage(number)
    return pdf[number - 1]


def page_image(path: str, number: int) -> bytes:
    """Page *number* (from 1) as a PNG."""
    import pypdfium2 as pdfium

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(path)
        try:
            page = _open_page(pdf, number)
            width, height = page.get_size()
            image = page.render(scale=min(_IMAGE_WIDTH / width, _IMAGE_MAX_HEIGHT / height)).to_pil().convert("RGB")
            page.close()
        finally:
            pdf.close()
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _read_page(path: str, number: int) -> Tuple[int, float, float, str, List[Tuple[float, float, float, float]]]:
    """(pages in the PDF, width, height, text, box of each character), measured from the top left."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(path)
        try:
            page = _open_page(pdf, number)
            width, height = page.get_size()
            textpage = page.get_textpage()
            x, y = ctypes.c_int(), ctypes.c_int()

            def from_top_left(px: float, py: float) -> Tuple[float, float]:
                # PDFium does the turning and cropping, exactly as for the picture.
                # It answers in whole pixels, hence the large scale.
                raw.FPDF_PageToDevice(page, 0, 0, round(width * 100), round(height * 100), 0, px, py, x, y)
                return x.value / 100, y.value / 100

            characters, boxes = [], []
            for i in range(textpage.count_chars()):
                characters.append(chr(raw.FPDFText_GetUnicode(textpage, i)))
                left, bottom, right, top = textpage.get_charbox(i, loose=True)
                (ax, ay), (bx, by) = from_top_left(left, bottom), from_top_left(right, top)
                boxes.append((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)))
            total = len(pdf)
            textpage.close()
            page.close()
        finally:
            pdf.close()
    return total, width, height, "".join(characters), boxes


def find_marks(path: str, number: int, parts: List[Tuple[str, bool]]) -> Dict:
    """
    Where the marked words of a passage are on page *number*. *parts* is the
    passage in pieces, each with whether it is marked.

    "marks" are [left, top, width, height] as shares of the page, so they fit the
    picture at any size. "has_text" is False for a page that is only a picture.
    """
    total, width, height, text, boxes = _read_page(path, number)
    page = _words(text)

    passage_text = "".join(part for part, _ in parts)
    marked, end = [], 0
    for part, is_marked in parts:
        if is_marked:
            marked.append((end, end + len(part)))
        end += len(part)
    # " … " is where the passage left something out: what follows is another line.
    passage = _words(passage_text)
    lines, line, before = [], 0, 0
    for word in passage:
        gap = passage_text[before:word.start]
        line += "\n" in gap or "…" in gap
        lines.append(line)
        before = word.end

    def same_row(a: int, b: int) -> bool:
        (_, top, _, bottom), (_, other_top, _, other_bottom) = boxes[page[a].start], boxes[page[b].start]
        return top <= (other_top + other_bottom) / 2 <= bottom

    placed = _places([w.text for w in passage], lines, [w.text for w in page], same_row)
    found = sorted({placed[i] for i, w in enumerate(passage)
                    if i in placed and any(s < w.end and w.start < e for s, e in marked)})

    # Words that follow each other share one mark, with what is between them.
    runs: List[List[int]] = []
    for at in found:
        if runs and runs[-1][1] == at - 1:
            runs[-1][1] = at
        else:
            runs.append([at, at])
    marks = [box for first, last in runs
             for box in _join([boxes[i] for i in range(page[first].start, page[last].end) if text[i].isprintable()
                               and not text[i].isspace()])]
    return {
        "page": number,
        "pages": total,
        "width": width,
        "height": height,
        "has_text": bool(page),
        "marks": [[round(v, 5) for v in (x0 / width, y0 / height, (x1 - x0) / width, (y1 - y0) / height)]
                  for x0, y0, x1, y1 in marks],
    }
