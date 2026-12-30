"""
agents/table_lookup.py — Was a number copied from the wrong table or row?

Some documents repeat one table per year ("... First Leased in 2019", "... First
Leased in 2020"): same rows, same columns, different values. The number check in
reflection.py passes any number found anywhere in the text, so a value read from
the neighbouring year's table, or from another row, looks as good as the right one.

  - numbers_from_another_year: the question names a year, the tables are split by
    year, and the number is only in another year's table.
  - numbers_from_another_row: the rows are ranges ("72,000 | 74,000 | ..."), an
    amount in the question falls in one of them, and the number is only in others.

Both only speak up when they are sure where a number belongs, and say nothing
when it also appears somewhere it may have been read from. Neither can see a
wrong column in the right row, or a wrong row in a table without ranges.
"""

import re
from typing import Dict, List, Optional, Set, Tuple

_YEAR_RE: re.Pattern = re.compile(r"(?<![\d,.])(?:19|20)\d{2}(?![\d%]|[,.]\d)")
_NUMBER_RE: re.Pattern = re.compile(r"(?<![\d.])\d+(?:\.\d+)?")
_WORD_RE: re.Pattern = re.compile(r"[A-Za-z]{2,}")
# "page 57", "Appendix A-3", "year 3", "3rd": where a value sits, not a value.
_POSITION_RE: re.Pattern = re.compile(
    r"\b(?:pages?|p\.|table|appendix|year|column|row|line|footnote)\s*#?\s*(?:[A-Z]-?)?\d{1,3}\b(?![,.]\d)"
    r"|\b\d+(?:st|nd|rd|th)\b",
    re.IGNORECASE,
)

# A row that starts with a range: "$72,000 | $74,000 | 55", "72,000 74,000 55".
# Thousands are matched exactly, so a footnote mark glued to a figure
# ("100,0002") isn't read as part of it.
_FIGURE = r"\$?\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
_RANGE_ROW_RE: re.Pattern = re.compile(rf"^\W*?{_FIGURE}\s*(?:\||-|\u2013|to\b)?\s*{_FIGURE}(.*)$")

_MIN_TITLE_WORDS = 3
_MIN_ROWS = 2                 # fewer isn't a table
_MIN_RANGE_ROWS = 3           # rows that must follow on from each other to be ranges
_MAX_LINES_BEFORE_ROWS = 12   # column headings between a title and its first row


def _numbers(text: str) -> Set[str]:
    return set(_NUMBER_RE.findall(text.replace(",", "")))


def _is_row(line: str) -> bool:
    numbers = len(_NUMBER_RE.findall(line.replace(",", "")))
    return numbers >= 2 and len(_WORD_RE.findall(line)) <= numbers


def _title_year(line: str) -> str:
    """The year in a line that could be a table's title, or ""."""
    years = set(_YEAR_RE.findall(line))
    if len(years) != 1 or "|" in line or len(_WORD_RE.findall(line)) < _MIN_TITLE_WORDS:
        return ""
    return years.pop()


def _split_tables(text: str) -> Tuple[List[Tuple[str, str, str]], str]:
    """([(title without its digits, year, title and rows)], everything else)."""
    lines = text.splitlines()
    tables: List[Tuple[str, str, str]] = []
    rest: List[str] = []
    i = 0
    while i < len(lines):
        year = _title_year(lines[i])
        end, rows = i + 1, 0
        while year and end < len(lines) and not _title_year(lines[end]):
            if _is_row(lines[end]):
                rows += 1
            elif rows and lines[end].strip():
                break       # the text after the table isn't part of it
            elif not rows and end - i > _MAX_LINES_BEFORE_ROWS:
                break
            end += 1
        if rows >= _MIN_ROWS:
            title = " ".join(re.sub(r"\d+", "#", lines[i]).lower().split())
            tables.append((title, year, "\n".join(lines[i:end])))
            i = end
        else:
            rest.append(lines[i])
            i += 1
    return tables, "\n".join(rest)


def _stated(claims: str) -> Set[str]:
    # Years are left out: naming one is not copying a value from its table.
    return _numbers(_YEAR_RE.sub(" ", _POSITION_RE.sub(" ", claims)))


def _tables_for_question(question: str, texts: List[str]) -> Tuple[List[str], List[str]]:
    """*texts* as (what an answer may be read from, other years' tables)."""
    asked = set(_YEAR_RE.findall(question))
    usable: List[str] = []
    families: Dict[str, List[Tuple[str, str]]] = {}
    for text in dict.fromkeys(texts):
        tables, rest = _split_tables(text)
        usable.append(rest)
        for title, year, body in tables:
            families.setdefault(title, []).append((year, body))

    other_years: List[str] = []
    for tables_of_title in families.values():
        split_by_year = len({year for year, _ in tables_of_title}) > 1
        for year, body in tables_of_title:
            (other_years if asked and split_by_year and year not in asked else usable).append(body)
    return usable, other_years


def numbers_from_another_year(question: str, claims: str, texts: List[str]) -> Set[str]:
    """Numbers in *claims* that *texts* only has in another year's table."""
    usable, other_years = _tables_for_question(question, texts)
    return (_stated(claims) & _numbers("\n".join(other_years))) - _numbers("\n".join(usable)) - _numbers(question)


def _range(line: str) -> Optional[Tuple[float, float, str]]:
    """(low, high, the values after them) if *line* starts with a range."""
    match = _RANGE_ROW_RE.match(line) if _is_row(line) else None
    if not match:
        return None
    low, high = (float(match.group(i).replace(",", "")) for i in (1, 2))
    return (low, high, match.group(3)) if low < high else None


def _split_rows(text: str, amounts: List[float]) -> Tuple[List[str], List[str], List[str]]:
    """
    Lines of *text* as (may be read for these amounts, rows for other amounts),
    then just the values, without the range, of the rows for these amounts.
    Only tables with a row for one of the amounts are split.
    """
    usable: List[str] = []
    other_rows: List[str] = []
    values_asked_for: List[str] = []
    run: List[Tuple[str, float, float, str]] = []

    def close() -> None:
        # An amount that is also a value in the table may not be what picks the
        # row: "At what score do I get $50 off?" asks the other way round.
        values = {float(n) for row in run for n in _numbers(row[3])}
        keys = [a for a in amounts if a not in values]
        # Both rows at a shared edge: tables differ on which one includes it.
        hits = [any(low <= a <= high for a in keys) for _, low, high, _ in run]
        split = len(run) >= _MIN_RANGE_ROWS and any(hits)
        for row, hit in zip(run, hits):
            (other_rows if split and not hit else usable).append(row[0])
            if split and hit:
                values_asked_for.append(row[3])
        run.clear()

    for line in text.splitlines():
        if not line.strip():
            continue
        found = _range(line)
        if found is None or (run and not 0 <= found[0] - run[-1][2] <= 1):
            close()
        if found is None:
            usable.append(line)
        else:
            run.append((line, *found))
    close()
    return usable, other_rows, values_asked_for


def numbers_from_another_row(question: str, claims: str, texts: List[str]) -> Set[str]:
    """Numbers in *claims* that *texts* only has in rows for other amounts than the question's."""
    amounts = [float(n) for n in _stated(question)]
    if not amounts:
        return set()
    usable: List[str] = []
    other_rows: List[str] = []
    for text in _tables_for_question(question, texts)[0]:
        ok, other, _ = _split_rows(text, amounts)
        usable += ok
        other_rows += other
    return (_stated(claims) & _numbers("\n".join(other_rows))) - _numbers("\n".join(usable)) - _numbers(question)


def confirmed_by_row(question: str, claims: str, texts: List[str]) -> bool:
    """
    True if every number in *claims* is a value in the row, and for a question
    about one year the table, that the question asks about.

    Stricter than the checks above, which stay silent when unsure: this has to
    find the row. It lets a bare "$102" through, which has no words to compare
    with the source. Whether the column is right is not known.
    """
    stated = _stated(claims) - _numbers(question)
    amounts = [float(n) for n in _stated(question)]
    asked = set(_YEAR_RE.findall(question))
    if not stated or not amounts or len(asked) > 1:
        return False

    values: List[str] = []
    title_years: Dict[str, Set[str]] = {}
    for text in dict.fromkeys(texts):
        tables, rest = _split_tables(text)
        for title, year, _ in tables:
            title_years.setdefault(title, set()).add(year)
        # A table without a year can't be confirmed as the year asked about.
        for body in [body for _, year, body in tables if not asked or year in asked] + ([] if asked else [rest]):
            values += _split_rows(body, amounts)[2]
    if not asked and any(len(years) > 1 for years in title_years.values()):
        return False        # one table per year, and the question doesn't say which
    return stated <= _numbers("\n".join(values))


# "State=Vermont, Births 2024=5039, Deaths 2024=6762": how CSV, DOCX and PDF rows are stored.
_CELL_RE = re.compile(r"([^=,|\n]+)=([^=,|\n]*)")


def asked_pair(question: str, source: str) -> Optional[Tuple[float, float]]:
    """
    The two table values the question compares or adds, or None unless there is
    only one way to read the question.

    "How many more deaths than births did Vermont have in 2024?" names one row
    (by its first cell) and exactly two of its columns, "Births 2024" and
    "Deaths 2024". Models often give the right result without the numbers behind
    it, so there is nothing in the answer to check it against.
    """
    asked = question.lower()
    asked_words = set(re.findall(r"\w+", asked))
    rows: Dict[str, Set[Tuple[Tuple[str, str], ...]]] = {}
    for line in source.lower().splitlines():
        if "=" not in line:
            continue
        cells = tuple((k.strip(), v.strip()) for k, v in _CELL_RE.findall(line))
        if len(cells) < 3:
            continue
        label = cells[0][1]
        if re.search(r"[^\W\d_]", label) and re.search(rf"(?<!\w){re.escape(label)}(?!\w)", asked):
            rows.setdefault(label, set()).add(cells)
    # "West Virginia" in the question is not about the row for Virginia.
    labels = [a for a in rows if not any(a != b and a in b for b in rows)]
    if len(labels) != 1 or len(rows[labels[0]]) != 1:
        return None

    values = []
    for name, value in next(iter(rows[labels[0]]))[1:]:
        words = set(re.findall(r"\w+", name))
        if words and words <= asked_words:
            if not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
                return None
            values.append(float(value))
    return (values[0], values[1]) if len(values) == 2 else None


def asked_difference(question: str, source: str) -> Optional[float]:
    """The difference between the asked_pair(). Which one is larger is not checked."""
    pair = asked_pair(question, source)
    return abs(pair[0] - pair[1]) if pair else None
