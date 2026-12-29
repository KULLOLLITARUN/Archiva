"""
ingestion/docling_reader.py - reads one PDF with Docling and writes what it found.

Not imported by the app: ingestion/docling_jobs.py runs it as a separate
program with the Python in DOCLING_DIR, because Docling needs a newer httpx
than the pinned groq client can work with. The app and this script share only
the command line and two kinds of output:

  stdout   one JSON object per line: {"done": 3, "total": 62}
  OUTPUT   {"entries": [{"page": 3, "text": "...", "kind": "text"|"table"}, ...]}
           in reading order; a table also has "title" and "columns" ("" if it has none)

    python -I -X utf8 docling_reader.py INPUT.pdf OUTPUT.json [--max-pages N]
    python -I -X utf8 docling_reader.py --download      (setup_docling.py)

Docling is imported inside the functions that need it, so the tests can check
the table code without having it installed.
"""

import argparse
import json
import os
import re
import sys
from typing import Dict, List, Tuple


_DOT_LEADER = re.compile(r"(?:\s?\.){4,}")      # "Tolls . . . . . . . 30"
_LEAD_IN_CHARS = 200


def _say(**event) -> None:
    try:
        print(json.dumps(event), flush=True)
    except OSError:
        # The app has gone away, so nobody is left to use the result. Docling
        # swallows exceptions raised in a progress callback; this gets through.
        os._exit(1)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _cell_text(cell) -> str:
    return _one_line(_DOT_LEADER.sub(" ", cell.text))


def _distinct(cells) -> list:
    """A merged cell fills several places in the grid; keep it once per row."""
    seen, kept = set(), []
    for cell in cells:
        place = (cell.start_row_offset_idx, cell.start_col_offset_idx)
        if place not in seen:
            seen.add(place)
            kept.append(cell)
    return kept


def table_lines(grid: List[list]) -> Tuple[str, List[str]]:
    """
    A table as its column names ("Quarter | Costs", "" if it has none) and one
    "Q1 | 80,000" line per row, with "-" for an empty cell.

    The names are not repeated in every row: with long ones, a row of seven
    short figures took 250 characters, and a table ten times its space.
    A row that is one merged cell (a sub-heading such as "Transportation"
    across the whole table) is written on its own.
    """
    rows = [row for row in grid if any(_cell_text(c) for c in row)]
    heading_rows = 0
    while heading_rows < len(rows) and all(c.column_header for c in rows[heading_rows] if _cell_text(c)):
        heading_rows += 1
    if heading_rows == len(rows):
        heading_rows = 0      # all headings and no values: treat them as values

    columns: List[str] = []
    group: List[str] = []
    for column in range(len(rows[0]) if rows and heading_rows else 0):
        parts: List[str] = []      # "2024" above "Revenue" becomes "2024 Revenue"
        for row in rows[:heading_rows]:
            part = _cell_text(row[column])
            if part and part not in parts:
                parts.append(part)
        # A name over several columns is written at the first of them only.
        same_group = len(parts) > 1 and parts[:-1] == group
        columns.append((parts[-1] if same_group else " ".join(parts)) or "-")
        group = parts[:-1]

    lines: List[str] = []
    for row in rows[heading_rows:]:
        cells = [c for c in _distinct(row) if _cell_text(c)]
        if len(cells) == 1 and cells[0].col_span > 1:
            lines.append(_cell_text(cells[0]))
            continue
        # Every column keeps its place, or a value would move under another name.
        lines.append(" | ".join(_cell_text(c) if _cell_text(c) and c.start_col_offset_idx == i else "-"
                                for i, c in enumerate(row)))
    return " | ".join(columns), lines


def lead_in(text: str) -> str:
    """
    What the text above a table calls it: the last paragraph, or the last
    sentence of a long one. Names a table that has no caption.
    """
    worded = [p for p in map(_one_line, text.split("\n\n")) if re.search(r"[^\W\d_]{3}", p)]
    line = worded[-1] if worded else ""       # stray marks such as "." and "(a)" name nothing
    if len(line) > _LEAD_IN_CHARS:
        line = re.split(r"(?<=[.!?])\s+", line)[-1]
    return line if len(line) <= _LEAD_IN_CHARS else ""


def add_text(entries: List[Dict], page: int, text: str) -> None:
    last = entries[-1] if entries else None
    if last and last["kind"] == "text" and last["page"] == page:
        last["text"] += "\n\n" + text
    else:
        entries.append({"page": page, "kind": "text", "text": text})


def add_table(entries: List[Dict], page: int, caption: str, columns: str, lines: List[str]) -> None:
    title = caption
    above = entries[-1] if entries else None
    if not title and above and above["kind"] == "text" and above["page"] == page:
        title = lead_in(above["text"])
        # A heading moves to its table. Left behind, it is what a search for the
        # table finds first: the right words, without the numbers.
        paragraphs = above["text"].split("\n\n")
        for i in reversed(range(len(paragraphs))):
            if title and _one_line(paragraphs[i]) == title:
                del paragraphs[i]
                break
        above["text"] = "\n\n".join(paragraphs)
        if not re.search(r"\w", above["text"]):
            entries.pop()
    entries.append({"page": page, "kind": "table", "title": title, "columns": columns, "text": "\n".join(lines)})


def add_margins(entries: List[Dict], margins: List[Dict]) -> List[Dict]:
    """
    Page headers and footers, put with the last text of their page. Added last,
    so that a page number never names the table below it; not on their own, or
    every page would have a passage that says only which page it is.
    """
    for margin in margins:
        texts = [e for e in entries if e["page"] == margin["page"] and e["kind"] == "text"]
        if texts:
            texts[-1]["text"] += "\n\n" + margin["text"]
        else:
            entries.append({"page": margin["page"], "kind": "text", "text": margin["text"]})
    return sorted(entries, key=lambda entry: entry["page"])


def texts_by_page(text: str, places) -> List[Tuple[int, str]]:
    """
    *text* split where it runs on to another page, as (page, text), so that an
    answer from the second half cites the page it is really on.

    Docling's positions are a character or two out after it has joined a
    hyphenated word, so the cut goes to the start of the word.
    """
    parts: List[Tuple[int, str]] = []
    page, start = places[0].page_no, 0
    for place in places[1:]:
        cut = text.rfind(" ", 0, place.charspan[0]) + 1
        if place.page_no != page and cut > start:
            parts.append((page, text[start:cut].strip()))
            page, start = place.page_no, cut
    parts.append((page, text[start:].strip()))
    return parts


def document_entries(document) -> List[Dict]:
    """
    The document as entries in reading order: the running text of a page, and
    each table on its own.

    A table's title is its caption, or else what stands right above it. Without
    one, a passage of bare rows says nothing about what the numbers are. The
    last heading is no substitute: it may belong to an earlier table,
    and a wrong name is worse than none.
    """
    from docling_core.types.doc import ContentLayer, ListItem, TableItem, TextItem

    entries: List[Dict] = []
    margins: List[Dict] = []
    tables = {table.self_ref: table_lines(table.data.grid) for table in document.tables}
    captions = {ref.cref for table in document.tables if tables[table.self_ref][1] for ref in table.captions}
    # Margins and the words inside figures are kept: the quick reading has them,
    # and a better reading must not lose text.
    layers = {ContentLayer.BODY, ContentLayer.FURNITURE}
    for item, _ in document.iterate_items(traverse_pictures=True, included_content_layers=layers):
        if not getattr(item, "prov", None):
            continue
        if isinstance(item, TableItem):
            if tables[item.self_ref][1]:
                add_table(entries, item.prov[0].page_no, _one_line(item.caption_text(document)), *tables[item.self_ref])
        elif isinstance(item, TextItem) and item.self_ref not in captions:
            text = _DOT_LEADER.sub(" ", item.text or item.orig).strip()      # a formula has only the original
            if not text:
                continue
            if isinstance(item, ListItem) and item.enumerated and item.marker:
                text = f"{item.marker} {text}"            # "see step 3" needs the 3
            for page, part in texts_by_page(text, item.prov):
                if item.content_layer == ContentLayer.BODY:
                    add_text(entries, page, part)
                else:
                    margins.append({"page": page, "text": part})
    return add_margins(entries, margins)


def _converter():
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions()
    options.do_ocr = False                 # scans have their own path (ingestion/ocr.py)
    options.do_table_structure = True
    # FAST took 27 s instead of 45 s for 12 pages, but dropped a cell.
    options.table_structure_options.mode = TableFormerMode.ACCURATE
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
    converter.initialize_pipeline(InputFormat.PDF)      # loads the models, or downloads them
    return converter


def read(source: str, output: str, max_pages: int) -> None:
    converter = _converter()

    def on_progress(event) -> None:
        if event.kind == "page_completed":
            _say(done=event.completed_pages, total=event.total_pages)

    result = converter.convert(source, page_range=(1, max_pages), progress_callback=on_progress)
    with open(output, "w", encoding="utf-8") as f:
        json.dump({"entries": document_entries(result.document)}, f)


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("source", nargs="?")
    args.add_argument("output", nargs="?")
    args.add_argument("--max-pages", type=int, default=10_000)
    args.add_argument("--download", action="store_true", help="only fetch the models")
    a = args.parse_args()
    if hasattr(os, "nice"):
        os.nice(10)      # questions come first; on Windows the app sets this when it starts us
    if a.download:
        _converter()
    elif a.source and a.output:
        read(a.source, a.output, a.max_pages)
    else:
        args.error("give a PDF and an output file, or --download")


if __name__ == "__main__":
    sys.exit(main())
