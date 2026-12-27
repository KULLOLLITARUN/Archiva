"""
agents/evidence.py — the part of a section that shows where an answer came from.

The model is prompted with whole sections (each chunk's metadata
"parent_text", up to PARENT_CHUNK_SIZE tokens), too much to read next to an
answer. The Evidence panel used to get the first 200 characters of the matched
chunk instead, so the account number or date an answer quoted was usually cut
off, or in another part of the section altogether.

supporting_excerpt() returns the lines and sentences of the section that
contain what the answer states. No LLM call: the answer's own words decide,
and a word counts for more the rarer it is in the section, so figures, ids and
names lead and "invoice" on every line of an invoice doesn't.
"""

import re
from collections import Counter
from typing import Dict, List, NamedTuple, Set, Tuple

from agents.reflection import CITATION_RE, answered_part
from config import STOPWORDS
from ingestion.chunker import is_table_text

# An excerpt aims for TARGET characters. It goes past that, up to LIMIT, only
# to fit a figure or id the answer states that isn't in it yet.
EXCERPT_TARGET_CHARS = 420
EXCERPT_LIMIT_CHARS  = 1000

_MAX_UNIT_CHARS  = 260   # a longer "sentence" (unpunctuated PDF text) is sliced
_MIN_PIECE_CHARS = 90    # a lone "IFSC EAST072K" gets its neighbouring lines
_JOIN_GAP_CHARS  = 130   # pieces this close read better with the gap left in
_WORTH_ADDING    = 0.4   # an ordinary sentence must add this much of the first one's score

_FIGURE, _NAME, _WORD = 4, 2, 1    # how telling one shared word is, before rarity

_GAP = " … "

# A number with thousands separators, or a word that may contain the joiners
# found in ids, file names and addresses.
_WORD_RE = re.compile(r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|[^\W_][\w@.'\-]*[^\W_]|[^\W_]")
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
# "supplied by **Northwind Systems**": a capital that doesn't start a sentence.
_NAME_RE = re.compile(r"(?<=[\w,;:)] )[^\W\d_a-z][\w@.'\-]*[^\W_]")
_UNIT_END_RE = re.compile(r"\n+|(?<=[.!?])[ \t]+")
_ABBREVIATION_RE = re.compile(r"\b(?:[A-Z][a-z]{0,2}|Prof)\.$")   # Fig. No. Dr. Ltd. J.
_LIST_LABEL_RE = re.compile(r"\w{1,2}[.)]")                       # "b) Click", "ii. Click"
_SPACE_RE = re.compile(r"\s")
# Models write "Build-Clone-1" and "M/S Northgate" with look-alike hyphens, spaces and
# quotes. One character for one, so positions in folded text fit the original.
_FOLD = {
    **{ord(c): "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"},
    **{ord(c): " " for c in "\u00a0\u2002\u2003\u2007\u2008\u2009\u200a\u202f\u3000"},
    ord("\u2019"): "'",
}


class _Unit(NamedTuple):
    start: int
    end: int
    words: Set[str]


def _forms(word: str) -> List[str]:
    """
    How *word* is compared, then what else it may be written as.
    "3,434.00" and "3434" are one figure; "14-May-2026" can also be met as
    "2026", "Build-Clone-1" as "Build Clone 1".
    """
    if _NUMBER_RE.fullmatch(word):
        whole, _, decimals = word.replace(",", "").partition(".")
        decimals = decimals.rstrip("0")
        return [f"{whole}.{decimals}" if decimals else whole]
    word = word.lower()
    return [word, *word.split("-")] if "-" in word else [word]


def _is_telling(form: str) -> bool:
    return form not in STOPWORDS and (len(form) > 1 or form.isdigit())


def _is_figure(form: str) -> bool:
    """A figure, date, id or address: what a reader checks first."""
    return len(form) > 1 and ("@" in form or any(ch.isdigit() for ch in form))


def _units(text: str) -> List[_Unit]:
    """*text* as sentences and lines, each with its position and words."""
    folded = text.translate(_FOLD)
    is_table = is_table_text(text)
    units: List[_Unit] = []

    def add(start: int, end: int) -> None:
        if text[start:end].strip():
            words = {f for w in _WORD_RE.findall(folded[start:end]) for f in _forms(w)}
            units.append(_Unit(start, end, words))

    def ends_here(end: int, following: int) -> bool:
        if not text[end:following].startswith("\n"):
            return not _ABBREVIATION_RE.search(text, max(0, end - 6), end)
        # PDF text is hard-wrapped: a line that starts in lower case carries
        # on the sentence above. Table rows and "b) ..." start afresh.
        wrapped = text[following:following + 1].islower() and not _LIST_LABEL_RE.match(text, following)
        return is_table or not wrapped

    breaks = [m.span() for m in _UNIT_END_RE.finditer(text) if ends_here(*m.span())]
    start = 0
    for end, following in breaks + [(len(text), len(text))]:
        while end - start > _MAX_UNIT_CHARS:
            cut = max(text.rfind(ch, start + _MAX_UNIT_CHARS // 2, start + _MAX_UNIT_CHARS) for ch in " \n")
            cut = cut if cut > 0 else start + _MAX_UNIT_CHARS
            add(start, cut)
            start = cut
        add(start, end)
        start = following
    return units


def _length(units: List[_Unit], picked: List[int]) -> int:
    return sum(units[i].end - units[i].start for i in picked)


def _pieces(units: List[_Unit], picked: List[int]) -> List[Tuple[int, int]]:
    """
    The picked units as stretches of text that read well: a short one gets the
    lines around it, and a small gap between two is filled in. What was picked
    comes first; this uses only the room it leaves under the limit.
    """
    room = EXCERPT_LIMIT_CHARS - _length(units, picked)
    pieces: List[Tuple[int, int]] = []
    for i in picked:
        first = last = i
        while units[last].end - units[first].start < _MIN_PIECE_CHARS and last - first + 1 < len(units):
            # The line above comes first: it is usually the label or heading.
            above = first > 0 and (i - first <= last - i or last + 1 == len(units))
            wider = (first - 1, last) if above else (first, last + 1)
            added = units[first].start - units[wider[0]].start + units[wider[1]].end - units[last].end
            if added > room:
                break
            room -= added
            first, last = wider
        start, end = units[first].start, units[last].end
        gap = start - pieces[-1][1] if pieces else 0
        if pieces and gap <= min(_JOIN_GAP_CHARS, max(room, 0)):
            room -= max(gap, 0)
            start, end = pieces[-1][0], max(pieces.pop()[1], end)
        pieces.append((start, end))
    return pieces


def _weigh(units: List[_Unit], answer: str) -> Tuple[Dict[str, float], Set[str]]:
    """The words *answer* shares with the section: what each is worth, and which are names."""
    stated = CITATION_RE.sub(" ", answered_part(answer)).translate(_FOLD).replace("*", "").replace("`", "")
    capitalised = set(_NAME_RE.findall(stated))
    found_in = Counter(w for u in units for w in u.words)
    worth: Dict[str, float] = {}
    names: Set[str] = set()
    for word in _WORD_RE.findall(stated):
        whole, *parts = _forms(word)
        # The parts only stand in for a whole the section spells differently;
        # counted as well, one id would outweigh everything else.
        for form in ([whole] if whole in found_in else parts):
            if form in found_in and _is_telling(form):
                kind = _FIGURE if _is_figure(form) else _NAME if word in capitalised else _WORD
                worth[form] = max(worth.get(form, 0.0), kind / found_in[form])
                if kind == _NAME:
                    names.add(form)
    return worth, names


def _pick(units: List[_Unit], answer: str) -> List[int]:
    """Indexes of the units that together contain what *answer* states."""
    worth, names = _weigh(units, answer)
    left = set(worth)                      # stated by the answer and not in a picked unit yet
    candidates = set(range(len(units)))
    picked: List[int] = []
    first_gain = 0.0
    while left and candidates:
        gain = {i: sum(worth[w] for w in units[i].words & left) for i in candidates}
        # Of two lines with the same missing figure, the one that also shares
        # the answer's other words is the one the answer is about.
        best = max(candidates, key=lambda i: (gain[i] + 0.25 * sum(worth.get(w, 0) for w in units[i].words), -i))
        candidates.discard(best)
        new = units[best].words & left
        if not new:
            continue
        if picked:
            with_it = sorted([*picked, best])
            if any(_is_figure(w) for w in new):
                worth_it = _length(units, with_it) <= EXCERPT_LIMIT_CHARS
            else:                          # one everyday word in common proves nothing
                telling = bool(new & names) or (len(new) > 1 and gain[best] >= _WORTH_ADDING * first_gain)
                worth_it = telling and sum(e - s for s, e in _pieces(units, with_it)) <= EXCERPT_TARGET_CHARS
            if not worth_it:
                continue
        first_gain = first_gain or gain[best]
        picked.append(best)
        left -= new
    return sorted(picked)


def _around(section: str, matched: str) -> Tuple[int, int]:
    """About TARGET characters of *section* from where *matched* begins."""
    first_words = r"\s+".join(re.escape(w) for w in matched.split()[:8])
    begins = re.search(first_words, section) if first_words else None
    start = begins.start() if begins else 0
    if len(section) - start <= EXCERPT_TARGET_CHARS:      # near the end: include what leads up to it
        start = len(section) - EXCERPT_TARGET_CHARS
        space = _SPACE_RE.search(section, start, len(section) - 1)
        return space.end() if space else start, len(section)
    end = section.rfind(" ", start + 1, start + EXCERPT_TARGET_CHARS)
    return start, end if end > 0 else start + EXCERPT_TARGET_CHARS


def supporting_excerpt(section: str, answer: str, matched: str = "") -> str:
    """
    The part of *section* that contains what *answer* states, with " … " where
    text was left out. A section short enough to read is returned whole.

    *matched* is the chunk search found; an answer that shares no telling word
    with the section gets the text from there on instead.
    """
    if len(section) <= EXCERPT_TARGET_CHARS:
        return section
    units = _units(section)
    picked = _pick(units, answer)
    pieces = _pieces(units, picked) if picked else [_around(section, matched)]
    text = _GAP.join(section[s:e].strip() for s, e in pieces)
    if section[:pieces[0][0]].strip():
        text = "… " + text
    if section[pieces[-1][1]:].strip():
        text += " …"
    return text
