"""
agents/reflection.py — Pure-Python answer quality evaluator.

Upgrade (Part 1.2 / structured failure classification):
  reflect() now returns two additional keys:
    "valid"        : bool  — True when decision == "accept"
    "failure_type" : str   — structured enum used by root_cause.py

Failure type mapping:
  RETRIEVAL_FAILURE      ← no results, answer_too_short, low_overlap (mild)
  INSUFFICIENT_CONTEXT   ← low_overlap on retry (need more chunks)
  HALLUCINATION          ← ungrounded_numbers, wrong_year_table,
                           wrong_table_row, possible_contradiction
  FORMAT_ERROR           ← answer_too_long
  UNKNOWN                ← anything else

Original design principles retained:
  - Single Responsibility: one function per concern, clear helper split.
  - No magic numbers: all thresholds from config or named constants.
  - Zero LLM calls: deterministic and fast.
  - Full type annotations: no implicit Any.
"""

import math
import re
from typing import Dict, List, Optional, Set, Tuple

from config import GROQ_STRONG, MIN_OVERLAP_RATIO, STOPWORDS
from agents.table_lookup import asked_difference, asked_pair, asked_rows, confirmed_by_row, numbers_from_another_row, numbers_from_another_year

# ── Named constants ────────────────────────────────────────────────────────────

_MIN_ANSWER_WORDS:    int   = 8
_MAX_ANSWER_WORDS:    int   = 500
_CONF_SCALE:          float = 3.0
_CONF_RETRY_PENALTY:  float = 0.2
_CONF_MIN:            float = 0.1

# Words that negate whatever they govern, matched on word boundaries (so "no"
# never fires inside "know"/"note", nor "not" inside "another"). Contractions
# ("doesn't", "isn't", ...) are covered by the n't alternative.
_NEGATION_WORD_RE: re.Pattern = re.compile(
    r"\b(?:no|not|never|none|neither|nor|without|cannot|\w+n't)\b"
)

_NUMBER_PATTERN: re.Pattern = re.compile(r"\b\d[\d,\.%/-]*\b")

# Inline citations, "[Source: file.pdf | Page 1]" (or 【...】), name the file
# and page an answer came from. They're provenance, not claims, so they're
# removed before checking: "Invoice_page-0001.pdf" would otherwise be read
# as the ungrounded number "0001". (Reflection used to get away without
# this because each chunk's text carried the same citation header.)
# Same pattern as main.py's; validator.py imports it from here.
CITATION_RE: re.Pattern = re.compile(r"[\[【]\s*Source:[^\]】]*[\]】]", re.IGNORECASE)

# Numbers that label a document's structure rather than state a fact. The
# grounding checks require every number in an answer to appear verbatim in the
# retrieved text, and these failed it whenever the model numbered its own list
# ("5. **Phase 4**") or named a step the retrieved chunks spell differently
# ("Step 1.2" vs "STEP 1.2 — ..."), so a correct, cited how-to answer was
# replaced with "Not found in the document". They are removed from the answer
# before the check; every other number (amounts, dates, ports, versions) must
# still be in the source.
#   "Step 1.2", "Phase 4", "Section 3.1.2"
_LABEL_WORD_NUMBER_RE: re.Pattern = re.compile(
    r"\b(?:step|phase|section|part|stage|chapter|clause|article|appendix|item|task)s?"
    r"\s*#?\s*\d+(?:\.\d+)*",
    re.IGNORECASE,
)
#   "5. Do this" / "- 2) Do that" at the start of a line
_LIST_ORDINAL_RE: re.Pattern = re.compile(
    r"^\s*(?:[-*•]\s+)?\d{1,2}[.)](?=\s)", re.MULTILINE,
)
#   "1.1 Create a snapshot" at the start of a line, a table cell, or after <br>,
#   unless a unit follows ("1.5 GB" is a fact, not a label).
_OUTLINE_LABEL_RE: re.Pattern = re.compile(
    r"(?:^|\||<br\s*/?>)\s*(?:[-*•]\s+)?(\d{1,2}(?:\.\d{1,2})+)"
    r"(?=\s+(?!(?:[kmgt]i?b|bytes?|ms|s|sec|seconds?|min|minutes?|h|hrs?|hours?|days?"
    r"|weeks?|months?|years?|x|percent|ghz|mhz|cores?|vcpus?|users?)\b)[A-Za-z])",
    re.IGNORECASE | re.MULTILINE,
)

# ── Partly answered questions ──────────────────────────────────────────────────
# The prompt tells the model to write "Not found in the document" for anything
# the context lacks, so a two-part question often comes back as one answered
# part plus that sentence. Finding the phrase anywhere used to refuse the whole
# answer and throw the answered part away.

NOT_FOUND_RE: re.Pattern = re.compile(r"\bnot\s+found\s+in\s+the\s+documents?\b", re.IGNORECASE)

_SENTENCE_END_RE: re.Pattern = re.compile(r"(?<=[.!?])\s+")
_JOINER_RE: re.Pattern = re.compile(
    r"\s*;\s*|,?\s+(?:and|but|while|whereas|however|although|though)\s+", re.IGNORECASE,
)
# Tells "The fee is 500 and the date is not found" (a fact, then a gap) from
# "The names and addresses are not found" (one gap): only the first has a
# statement before the "and". \x00 is a hidden citation, see answered_part().
_ASSERTS_RE: re.Pattern = re.compile(r"\d|\x00|\b(?:is|are|was|were|has|have|will|must)\b", re.IGNORECASE)
_HIDDEN_CITATION_RE: re.Pattern = re.compile(r"\x00(\d+)\x00")
# "**When does it renew?**": the heading agents/loop.py puts over each sub-answer.
_QUESTION_HEADING_RE: re.Pattern = re.compile(r"\s*\*\*.+\?\*\*\s*")

# Other ways of saying the documents lack something, which models add around
# the phrase ("The document does not mention stock options."). Not an answer.
_ABSENCE_RE: re.Pattern = re.compile(
    r"\b(?:do|does|did)(?:\s+not|n't)\s+(?:mention|contain|state|specify|include|provide|say|cover)"
    r"|\bno\s+(?:information|mention|details?)\b"
    r"|\bnot\s+(?:mentioned|stated|specified|provided|covered)\b",
    re.IGNORECASE,
)


def _drop_not_found_clause(sentence: str) -> str:
    """*sentence* without its "not found" clause; other clauses that state something stay."""
    match = NOT_FOUND_RE.search(sentence)
    if not match:
        return sentence
    before, after = sentence[:match.start()], sentence[match.end():]
    kept: List[str] = []
    joins = list(_JOINER_RE.finditer(before))
    if joins:
        kept.append(before[:joins[-1].start()])
    join = _JOINER_RE.search(after)
    if join:
        kept.append(_drop_not_found_clause(after[join.end():]))
    return " ".join(clause for clause in kept if _ASSERTS_RE.search(clause))


def answered_part(answer: str) -> str:
    """
    *answer* without its "Not found in the document" statements: what it
    actually claims, so what the grounding checks should look at. Unchanged
    when it has none, empty when it says nothing else.
    """
    if not NOT_FOUND_RE.search(answer):
        return answer

    # Citations are hidden while splitting: file names contain "and" and ". ".
    citations: List[str] = []

    def hide(match: re.Match) -> str:
        citations.append(match.group(0))
        return f"\x00{len(citations) - 1}\x00"

    lines: List[str] = []
    gap_below = text_below = False   # what sits under the current line, up to the next heading
    for line in reversed(CITATION_RE.sub(hide, answer).splitlines()):
        if _QUESTION_HEADING_RE.fullmatch(line):
            # A sub-question with nothing left under it wasn't answered; its own
            # wording and numbers aren't claims.
            if text_below or not gap_below:
                lines.append(line)
            gap_below = text_below = False
            continue
        if NOT_FOUND_RE.search(line):
            gap_below = True
            line = " ".join(filter(None, map(_drop_not_found_clause, _SENTENCE_END_RE.split(line))))
        if re.search(r"[^\W_]", _HIDDEN_CITATION_RE.sub("", line)):
            text_below = True
            lines.append(line)

    kept = "\n".join(reversed(lines))
    return _HIDDEN_CITATION_RE.sub(lambda m: citations[int(m.group(1))], kept)


def _answers_something(query: str, answer: str, part: str, chunks: List[dict]) -> bool:
    """
    True if *part* (answered_part(answer)) tells the user something, rather
    than being commentary around a plain "Not found in the document."
    """
    opening = CITATION_RE.sub("", answer).lstrip(" *_>#-")
    bare_refusal = NOT_FOUND_RE.match(opening)
    if bare_refusal and re.match(r"[*_\s]*(?:[.!]|$)", opening[bare_refusal.end():], re.MULTILINE):
        # "Not found in the document. The context only covers leave." The prompt
        # requires a citation on every claim, so without one it's an explanation.
        if not CITATION_RE.search(part):
            return False

    sentences = _SENTENCE_END_RE.split(CITATION_RE.sub(" ", part).replace("\n", ". "))
    facts = strip_structural_numbers(" ".join(s for s in sentences if not _ABSENCE_RE.search(s)))
    if set(_extract_numbers(facts)) - set(_extract_numbers(query)):
        return True   # whether the number is right is for the grounding check
    new_words = {w for w in _filter_stopwords(facts) - _filter_stopwords(query) if len(w) > 2}
    return bool(new_words & _filter_stopwords(_all_chunk_text(chunks)))


# ── Failure type constants ────────────────────────────────────────────────────

_FT_RETRIEVAL     = "RETRIEVAL_FAILURE"
_FT_INSUFFICIENT  = "INSUFFICIENT_CONTEXT"
_FT_HALLUCINATION = "HALLUCINATION"
_FT_OUTDATED      = "OUTDATED_DATA"  # kept for the root_cause.py mapping table;
                                      # _map_failure_type() below never returns
                                      # it — staleness isn't derivable from a
                                      # query/answer/chunks alone the way the
                                      # other failure types are, so REINGEST is
                                      # operator-triggered only, not reflected
                                      # into automatically. See main.py's
                                      # GET /admin/reingestion-queue docstring.
_FT_FORMAT        = "FORMAT_ERROR"
_FT_UNKNOWN       = "UNKNOWN"


# ── Internal helpers ──────────────────────────────────────────────────────────

def _filter_stopwords(text: str) -> Set[str]:
    """Return lowercase non-stopword tokens from *text*."""
    return {
        word
        for word in re.findall(r"[a-z]+", text.lower())
        if word not in STOPWORDS
    }


def is_bare_number(claims: str) -> bool:
    """True if *claims* states a number and nothing the overlap checks can compare."""
    return bool(_extract_numbers(claims)) and not _filter_stopwords(claims)


def _all_chunk_text(chunks: List[dict]) -> str:
    # The text the model was shown: the loop prompts with each chunk's parent
    # section (_context_text, see agents/loop.py "Parent-context expansion"),
    # not the chunk's own text. Checking against the shorter child text
    # flagged facts copied correctly from the section as ungrounded and
    # retried or refused right answers. Same source text validator.py uses.
    # On separate lines, so the last table row of one doesn't run into the next.
    return "\n".join(c.get("_context_text") or c.get("text", "") for c in chunks).lower()


def _compute_overlap(answer: str, chunks: List[dict]) -> float:
    answer_words = _filter_stopwords(answer)
    chunk_words  = _filter_stopwords(_all_chunk_text(chunks))
    shared = len(answer_words & chunk_words)
    return shared / max(len(answer_words), 1)


def _extract_numbers(text: str) -> List[str]:
    return _NUMBER_PATTERN.findall(text)


def strip_structural_numbers(text: str) -> str:
    """*text* with list ordinals and step/section labels blanked out (see above)."""
    text = _LABEL_WORD_NUMBER_RE.sub(" ", text)
    text = _LIST_ORDINAL_RE.sub(" ", text)
    return _OUTLINE_LABEL_RE.sub(lambda m: m.group(0).replace(m.group(1), " "), text)


def _normalize_number_text(text: str) -> str:
    """
    Collapse formatting differences that don't change a number's meaning:
    thousands-separator commas ("1,000" -> "1000") and whitespace between a
    digit and a trailing "%" ("50 %" -> "50%"). Applied to both the answer
    and the chunk text before comparison so cosmetic reformatting by the
    LLM isn't mistaken for a hallucinated number.
    """
    text = re.sub(r"(\d)\s+%", r"\1%", text)
    return text.replace(",", "")


_MAX_SUM_VERIFY_POOL: int = 12   # cap subset-sum search regardless of chunk size


def _plain_numeric_value(number_str: str) -> Optional[float]:
    """
    Parse *number_str* as a plain numeric value for arithmetic
    verification, or None if it's not a clean number — a date
    ("2024-01-01"), a fraction ("3/4"), etc. aren't meaningful as table
    values to sum, and treating them as such would risk false-clearing a
    genuinely fabricated number that happens to coincide with some sum.
    """
    s = number_str.rstrip("%")
    if not re.fullmatch(r"\d+(\.\d+)?", s):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _achievable_sums(values: List[float], max_pool: int = _MAX_SUM_VERIFY_POOL) -> Set[float]:
    """
    Every sum achievable by adding together any subset (2+ terms — a
    single grounded value is already covered by the direct verbatim
    check in _numbers_are_grounded) of *values*. Capped to the first
    `max_pool` values so this stays bounded regardless of how many
    numbers a chunk contains (2^12 = 4096 combinations, trivial).
    """
    pool = values[:max_pool]
    reachable: Set[float] = {0.0}
    for v in pool:
        reachable |= {s + v for s in reachable}
    return reachable


def _isclose_to_any(value: float, candidates: Set[float]) -> bool:
    return any(math.isclose(value, c, rel_tol=1e-9, abs_tol=1e-6) for c in candidates)


def without_restated(ungrounded: Set[str], stated: Set[str], asked: Set[str]) -> Set[str]:
    """
    *ungrounded* without the numbers the answer only repeats from the question.

    "For a car worth $71,000 the amount is $256" was refused as made up: the
    table has a row for 70,000 to 72,000, and $71,000 came from the question.
    Allowed only beside a number that is new and grounded. An answer with none,
    such as "Yes, the fee is $500", states the asker's number as a fact.
    """
    return ungrounded - asked if stated - asked - ungrounded else ungrounded


def _numbers_with_context(text: str, source: str) -> List[tuple]:
    """(match, value or None, is a percentage, is in the source) for every number in *text*."""
    in_source = set(_extract_numbers(_normalize_number_text(source)))
    found = []
    for match in _NUMBER_PATTERN.finditer(text):
        number = match.group().replace(",", "").rstrip("%")
        percent = text[match.end():match.end() + 2].lstrip().startswith("%")
        known = number in in_source or number + "%" in in_source
        found.append((match, _plain_numeric_value(number), percent, known))
    return found


def _blank(text: str, spans: List[Tuple[int, int]]) -> str:
    for start, end in reversed(spans):
        text = text[:start] + " " + text[end:]
    return text


_DIFFERENCE_REACH: int = 4      # how many numbers away, on either side, the two may be


def without_checked_differences(text: str, source: str, question: str = "") -> str:
    """
    *text* without the numbers it correctly works out by subtraction.

    "1,723 more deaths than births (6,500 minus 4,777)" was refused, because
    1,723 is not in the source. It counts if the answer shows both numbers close
    by, both are in the source, and the result is exact; or if it is the
    difference between the two table values the question names (see
    asked_difference). Otherwise a difference is not enough: among the many
    numbers of a table, some pair is nearly always the right distance apart, so
    a made-up number would pass too.
    """
    asked_for = asked_difference(question, source)
    found = _numbers_with_context(text, source)
    spans = []
    for i, (match, value, percent, known) in enumerate(found):
        if value is None or known:
            continue
        if asked_for is not None and not percent and math.isclose(asked_for, value, rel_tol=1e-9, abs_tol=1e-6):
            spans.append(match.span())
            continue
        near = found[max(0, i - _DIFFERENCE_REACH):i] + found[i + 1:i + 1 + _DIFFERENCE_REACH]
        shown = [(v, p) for _, v, p, ok in near if ok and v is not None]
        # "20 percentage points" may come from 50% and 30%, but "20%" not from 50 and 30.
        if any(
            math.isclose(a - b, value, rel_tol=1e-9, abs_tol=1e-6) and pa == pb and (pa or not percent)
            for a, pa in shown for b, pb in shown if a > b
        ):
            spans.append(match.span())
    return _blank(text, spans)


_TOTAL_WORD_RE: re.Pattern = re.compile(r"\b(?:total|totals|totall?ed|altogether|combined|sum|in all|together)\b", re.IGNORECASE)
_NAME_RE: re.Pattern = re.compile(r"\b[A-Z]\w+")
_YEAR_VALUE = range(1900, 2101)
_MAX_TERMS: int = 14


def _adds_up(value: float, percent: bool, terms: List[tuple]) -> bool:
    """True if some unbroken run of two or more of *terms* (value, percentage) adds up to *value*."""
    for start in range(len(terms)):
        total = terms[start][0]
        for number, is_percent in terms[start + 1:]:
            if is_percent != terms[start][1]:
                break
            total += number
            if math.isclose(total, value, rel_tol=1e-9, abs_tol=1e-6) and percent == is_percent:
                return True
    return False


def _sentence_adds_up(value: float, source: str, text: str) -> bool:
    """
    True if all the numbers of one source sentence add up to *value*, and *text*
    names whatever that sentence is about: Contoso's total is not Northwind's.
    """
    named_in_text = {w.lower() for w in re.findall(r"\w+", text)}
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", _join_wrapped_lines(source)):
        names = {w.lower() for w in _NAME_RE.findall(sentence) if _filter_stopwords(w)}
        if not names or not names <= named_in_text:
            continue
        values = [_plain_numeric_value(n) for n in _extract_numbers(_normalize_number_text(sentence))]
        values = [v for v in values if v not in _YEAR_VALUE]
        if len(values) > 1 and None not in values and math.isclose(sum(values), value, rel_tol=1e-9, abs_tol=1e-6):
            return True
    return False


def without_checked_sums(text: str, source: str, question: str = "") -> str:
    """
    *text* without the totals that can be checked, for the output validator.

    It warned about every total, right or wrong: "$50,000 (licences $42,000 +
    support $8,000)" is not in the source. _numbers_are_grounded() accepts any
    sum of the source's numbers, which is enough to show an answer but not to
    call it checked, so here the numbers must be known: shown beside the total,
    all those of one source sentence, or the table values the question adds: two
    columns of one row (asked_pair) or one column of several rows (asked_rows).
    """
    found = _numbers_with_context(text, source)
    is_total = _TOTAL_WORD_RE.search(question) or _TOTAL_WORD_RE.search(text)
    asked_for = []
    if _TOTAL_WORD_RE.search(question):
        asked_for = [sum(values) for values in (asked_pair(question, source), asked_rows(question, source)) if values]
    spans = []
    for i, (match, value, percent, known) in enumerate(found):
        if value is None or known:
            continue
        sides = (found[max(0, i - _MAX_TERMS):i], found[i + 1:i + 1 + _MAX_TERMS])
        shown = [[(v, p) for _, v, p, ok in side if ok and v is not None] for side in sides]
        # "2023: 40, 2024: 60, total 100": the years are not part of the sum.
        shown += [[(v, p) for v, p in side if v not in _YEAR_VALUE] for side in shown]
        if (
            any(_adds_up(value, percent, side) for side in shown)
            or (not percent and any(math.isclose(total, value, rel_tol=1e-9, abs_tol=1e-6) for total in asked_for))
            or (not percent and is_total and _sentence_adds_up(value, source, text))
        ):
            spans.append(match.span())
    return _blank(text, spans)


def _numbers_are_grounded(answer: str, chunk_text: str, question: str = "") -> bool:
    """
    Check that every number in *answer* is grounded: either it appears
    verbatim in *chunk_text*, or it's exactly explainable as the sum of a
    small set of numbers that DO appear in *chunk_text* — e.g. an LLM
    correctly summing a table column ("total costs" = 80000 + 85000 +
    90000 + 95000 = 350000) shouldn't be flagged as a hallucination just
    because "350000" itself isn't written anywhere in the source.

    This is a narrow, bounded exception, not a general "trust computed
    numbers" rule: a number that doesn't match any subset sum of the
    grounded values is still rejected, same as before. Differences have their
    own, stricter rule: see without_checked_differences().
    """
    normalized_answer = _normalize_number_text(
        without_checked_differences(strip_structural_numbers(answer), chunk_text, question))
    normalized_chunk  = _normalize_number_text(chunk_text)

    stated     = set(_extract_numbers(normalized_answer))
    ungrounded = without_restated(
        {n for n in stated if n not in normalized_chunk}, stated,
        set(_extract_numbers(_normalize_number_text(question))),
    )
    if not ungrounded:
        return True

    grounded_values = [
        v for v in (
            _plain_numeric_value(n) for n in _extract_numbers(normalized_chunk)
        ) if v is not None
    ]
    if not grounded_values:
        return False

    achievable = _achievable_sums(grounded_values)
    for number_str in ungrounded:
        value = _plain_numeric_value(number_str)
        if value is None or not _isclose_to_any(value, achievable):
            return False
    return True


# How far BEFORE a keyword a negation word may sit and still be said to
# negate it: at most this many words between the two, all in the same clause.
# "There is no warranty coverage" -> negates "warranty"; "no coverage for
# accidental damage" -> negates "accidental". But "it never modifies the
# original VM" does NOT negate "vm" (3 words in between): that negation
# belongs to "modifies", and the sentence still asserts the VM exists.
_NEGATION_REACH_WORDS: int = 2
_NEGATION_LOOKBACK_CHARS: int = 60   # cap on text scanned before a keyword

# Words/punctuation that end a clause. A negation never reaches across these,
# so "...specialized VM -> approach is safer because it never modifies..."
# can't smuggle "never" back onto a keyword in an earlier clause.
_CLAUSE_BREAK_RE: re.Pattern = re.compile(
    r"[.;:!?\n()\[\]\u2192\u2014\u2013]|,|\b(?:because|but|so|which|while|whereas|however|although)\b"
)

_TRAILING_NEGATION_RE: re.Pattern = re.compile(r"\bnot (?:mentioned|stated|specified|provided|covered)\b")
_TRAILING_REACH_WORDS: int = 3      # "X is not mentioned": negation FOLLOWS the keyword


def _is_negated_at(text: str, idx: int, end: int) -> bool:
    """
    True if the keyword occurrence text[idx:end] is negated BY a negation
    word that governs it: one from _NEGATION_WORD_RE within
    _NEGATION_REACH_WORDS words before it in the same clause, or
    "not mentioned" (and similar) within a few words after it in the same clause.
    """
    before = text[max(0, idx - _NEGATION_LOOKBACK_CHARS):idx]
    breaks = list(_CLAUSE_BREAK_RE.finditer(before))
    if breaks:
        before = before[breaks[-1].end():]

    negations = list(_NEGATION_WORD_RE.finditer(before))
    if negations:
        gap_words = before[negations[-1].end():].split()
        if len(gap_words) <= _NEGATION_REACH_WORDS:
            return True

    after = text[end: end + _NEGATION_LOOKBACK_CHARS]
    clause_end = _CLAUSE_BREAK_RE.search(after)
    if clause_end:
        after = after[:clause_end.start()]
    leading = " ".join(after.split()[: _TRAILING_REACH_WORDS + 2])
    return _TRAILING_NEGATION_RE.search(leading) is not None


_STEM_SUFFIXES = ("ing", "ed", "es", "s", "e")


def _stem(word: str) -> str:
    """Strip one common English ending: deallocated/deallocate -> deallocat."""
    for suffix in _STEM_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def _occurrences(text: str, kw: str):
    """
    (start, end) of every whole-word occurrence of *kw* or a simple inflection
    of it. Whole-word: the query word "run" must not match inside "runbook"
    (seen live - the source title "VM Cloning Runbook" counted as the source
    asserting "run", and a correct "does not run Sysprep" was flagged).
    Inflections: "deallocated" in the answer and "does not deallocate" in the
    source are the same word; exact matching missed that the source negates
    it and flagged a correct "it is not deallocated".
    """
    pattern = re.compile(r"\b" + re.escape(_stem(kw)) + r"(?:e|es|ed|ing|s|d)?\b")
    for match in pattern.finditer(text):
        yield match.start(), match.end()


_KEY_OR_LABEL_RE: re.Pattern = re.compile(r"\s*(?:[-*•]|\w{1,3}[.)]\s|[\w ]{1,40}:)")


def _join_wrapped_lines(text: str) -> str:
    """
    *text* with sentences that run over a line break put back on one line.

    PDF and text files break lines mid-sentence. A line break normally ends a
    clause, so "does not / incur charges" hid the source's own "not", and an
    answer repeating it was flagged as a contradiction. Only a line starting in
    lower case continues a sentence; list items and table rows stay apart, so
    "Covered: no / warranty: yes" doesn't become "no warranty".
    """
    lines = text.splitlines()
    out = lines[:1]
    for before, line in zip(lines, lines[1:]):
        continues = (
            line.lstrip()[:1].islower() and re.search(r"[\w,'’]\s*$", before)
            and not re.search(r"[=|]", before + line) and not _KEY_OR_LABEL_RE.match(line)
        )
        if continues:
            out[-1] = out[-1].rstrip() + " " + line.lstrip()
        else:
            out.append(line)
    return "\n".join(out)


def _has_contradiction(query: str, answer: str, chunk_text: str) -> bool:
    """
    Return True only when the answer appears to contradict the source about
    a query keyword.

    For a keyword to count, ALL of these must hold:
      - The answer negates it: a negation phrase GOVERNS the keyword (same
        clause, a few words before it - see _is_negated_at), not merely
        sits somewhere near it. An honest answer like "...the specialized VM
        approach is safer because it never modifies the original" contains
        "never" right next to "specialized" without denying anything about
        it; proximity alone used to flag that as a contradiction.
      - The question itself doesn't negate it. "What happens if the zones
        don't match?" answered with "...if the zones do not match, creation
        fails" merely repeats the question's own condition.
      - The source asserts the same keyword and NEVER negates it anywhere.
        If the source itself uses the keyword in a negated sense somewhere
        ("safe, no sysprep" / "does not run sysprep"), an answer negating it
        is faithful to the source, not contradicting it - and documents that
        contrast an old and a new approach do this constantly.

    Still a cheap heuristic, not entailment: it can miss subtle
    contradictions. It is tuned to avoid flagging correct answers, because a
    false flag triggers a retry and a "possible contradiction / 0%
    confident" badge on a right answer, which is worse than a miss here.
    """
    answer_lower = answer.lower()
    chunk_lower  = _join_wrapped_lines(chunk_text).lower()
    query_lower  = query.lower()

    for kw in _filter_stopwords(query):
        if not any(_is_negated_at(answer_lower, s, e) for s, e in _occurrences(answer_lower, kw)):
            continue
        if any(_is_negated_at(query_lower, s, e) for s, e in _occurrences(query_lower, kw)):
            continue   # the QUESTION negates it ("...if they don't match"); echoing that is not a contradiction

        source_positions = list(_occurrences(chunk_lower, kw))
        if not source_positions:
            continue
        if any(_is_negated_at(chunk_lower, s, e) for s, e in source_positions):
            continue   # the source negates it somewhere too: consistent, not contradictory
        return True

    return False




def _adds_grounded_fact(query: str, answer: str, chunks: List[dict]) -> bool:
    """True if *answer* has a content word that the chunks contain but the query doesn't."""
    new_words = _filter_stopwords(answer) - _filter_stopwords(query)
    return bool(new_words & _filter_stopwords(_all_chunk_text(chunks)))


def _build_confidence(overlap_ratio: float, attempt: int) -> float:
    base    = min(1.0, overlap_ratio * _CONF_SCALE)
    penalty = _CONF_RETRY_PENALTY * attempt
    return max(_CONF_MIN, base - penalty)


def _map_failure_type(reason: str, attempt: int) -> str:
    """
    Map a reflection reason string to a structured failure type enum value.
    Used by root_cause.py to select the appropriate healing action.
    """
    if reason in ("no_results_found", "explicit_not_found",
                  "no_chunks_retrieved", "answer_too_short",
                  "answer_too_short_max_attempts"):
        return _FT_RETRIEVAL

    if reason in ("low_overlap",):
        # First encounter → retrieval failure; subsequent → not enough context
        return _FT_RETRIEVAL if attempt == 0 else _FT_INSUFFICIENT

    if reason in ("low_overlap_retry_model",):
        return _FT_INSUFFICIENT

    if reason in ("ungrounded_numbers", "ungrounded_numbers_strong_model_failed",
                  "wrong_year_table", "wrong_table_row", "possible_contradiction"):
        return _FT_HALLUCINATION

    if reason in ("answer_too_long",):
        return _FT_FORMAT

    return _FT_UNKNOWN


# ── Public API ────────────────────────────────────────────────────────────────

def reflect(
    query: str,
    answer: str,
    chunks: List[dict],
    attempt: int,
    model_used: str,
    question: str = "",
) -> Dict:
    """
    Evaluate answer quality against retrieved chunks.
    Pure Python — no LLM calls. Fast and deterministic.

    question: what the user asked, when *query* is a rewrite of it. Only the
    user's own numbers may be repeated, not one a rewrite brought in.

    Returns:
        {
            "decision":     "accept" | "retry_search" | "retry_model" | "refuse",
            "reason":       str,
            "confidence":   float,
            "valid":        bool,        # NEW — True iff decision == "accept"
            "failure_type": str,         # NEW — structured failure classification
        }
    """
    answer_stripped = answer.strip()

    # ── Check 1: Explicit not-found marker ───────────────────────────────────
    # Refused only if that's all the answer says. When part of the question was
    # answered, the checks below run on that part (see answered_part()).
    partial  = NOT_FOUND_RE.search(answer_stripped) is not None
    answered = answered_part(answer_stripped)
    if partial and not _answers_something(query, answer_stripped, answered, chunks):
        return _decision("refuse", "explicit_not_found", 0.0, attempt)

    # A bare "$102" has no words for checks 2 and 4 to compare, so right ones
    # were thrown away. It counts only if its row in the table is found.
    claims = CITATION_RE.sub(" ", answered)
    texts  = [c.get("_context_text") or c.get("text", "") for c in chunks]
    confirmed = is_bare_number(claims) and confirmed_by_row(question or query, claims, texts)

    # ── Check 2: Answer too short ─────────────────────────────────────────────
    # A terse answer is fine when it carries a fact from the documents
    # ("Daniel Okafor is the account manager." is 6 words). Only short
    # answers that add nothing beyond the question ("Yes.", an echo of the
    # question) are retried. A partial answer already showed it adds something.
    word_count = len(answer_stripped.split())
    if not partial and not confirmed and word_count < _MIN_ANSWER_WORDS and not _adds_grounded_fact(query, answer_stripped, chunks):
        if attempt < 2:
            return _decision("retry_search", "answer_too_short", 0.0, attempt)
        return _decision("refuse", "answer_too_short_max_attempts", 0.0, attempt)

    # ── Check 3: No chunks retrieved ──────────────────────────────────────────
    if not chunks:
        return _decision("refuse", "no_chunks_retrieved", 0.0, attempt)

    # ── Pre-compute overlap ────────────────────────────────────────────────────
    overlap_ratio = 1.0 if confirmed else _compute_overlap(claims, chunks)
    chunk_text    = _all_chunk_text(chunks)

    # ── Check 4: Low word overlap ──────────────────────────────────────────────
    if overlap_ratio < MIN_OVERLAP_RATIO:
        if attempt < 2:
            return _decision("retry_search", "low_overlap", 0.0, attempt)
        return _decision("retry_model", "low_overlap_retry_model", 0.0, attempt)

    # ── Check 5: Hallucinated numbers ─────────────────────────────────────────
    if not _numbers_are_grounded(claims, chunk_text, question or query):
        if model_used != GROQ_STRONG:
            return _decision("retry_model", "ungrounded_numbers", 0.0, attempt)
        return _decision("refuse", "ungrounded_numbers_strong_model_failed", 0.0, attempt)

    # ── Check 5b: Number from another year's table, or another row ───────────
    # Never refused outright: a value that stays doubtful is shown as not
    # verified, rather than hiding an answer this check may have misjudged.
    if numbers_from_another_year(question or query, claims, texts):
        return _decision("retry_model", "wrong_year_table", 0.0, attempt)
    if numbers_from_another_row(question or query, claims, texts):
        return _decision("retry_model", "wrong_table_row", 0.0, attempt)

    # ── Check 6: Answer too long ──────────────────────────────────────────────
    if word_count > _MAX_ANSWER_WORDS and model_used != GROQ_STRONG:
        return _decision("retry_model", "answer_too_long", 0.0, attempt)

    # ── Check 7: Simple contradiction detection ────────────────────────────────
    # Not chunk_text: that is in lower case, which hides where sentences start.
    if _has_contradiction(query, claims, "\n\n".join(texts)):
        return _decision("retry_model", "possible_contradiction", 0.0, attempt)

    # ── Check 8: All checks passed ────────────────────────────────────────────
    confidence = _build_confidence(overlap_ratio, attempt)
    return _decision("accept", "passed_all_checks", confidence, attempt)


def should_force_strong_model(decision: dict, current_model: str) -> bool:
    """Return True if the reflection result demands GROQ_STRONG on next attempt."""
    return (
        decision["decision"] == "retry_model"
        and current_model != GROQ_STRONG
    )


# ── Private factory ────────────────────────────────────────────────────────────

def _decision(decision: str, reason: str, confidence: float, attempt: int) -> Dict:
    """Construct and return a standardised reflection result dict."""
    return {
        "decision":     decision,
        "reason":       reason,
        "confidence":   confidence,
        "valid":        decision == "accept",          # NEW
        "failure_type": _map_failure_type(reason, attempt),  # NEW
    }
