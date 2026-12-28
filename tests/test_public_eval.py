"""
Checks the evaluation set itself (eval/public_cases.json), so a question can't
fail, or pass, because its expected evidence isn't in the documents. No models
and no AI calls: running the evaluation is eval/run_public_eval.py's job.
"""

import json

import pytest

from eval.answer_grading import validate_case
from eval.run_public_eval import CASES, DOC_TYPES, DOCS_DIR, context_sections, holds, one_line
from ingestion.chunker import chunk_document
from ingestion.parser import parse_file

ALL_CASES = json.loads(CASES.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def sections():
    found = []
    for path in DOCS_DIR.iterdir():
        if path.suffix in DOC_TYPES:
            chunks = chunk_document(pages=parse_file(path.read_bytes(), path.name),
                                    file_id=path.stem, filename=path.name, file_type=path.suffix[1:])
            texts = {c["metadata"]["parent_id"]: c["metadata"]["parent_text"] for c in chunks}
            found += [(path.name, text) for text in texts.values()]
    return found


def test_the_set_is_large_enough_to_show_a_change():
    assert len([c for c in ALL_CASES if c.get("evidence")]) >= 50


def test_every_case_is_valid_and_has_its_own_id():
    assert {c["id"]: validate_case(c) for c in ALL_CASES if validate_case(c)} == {}
    assert len({c["id"] for c in ALL_CASES}) == len(ALL_CASES)


def test_every_piece_of_evidence_is_in_an_indexed_section(sections):
    # Also catches a document outgrowing MAX_CHUNKS_PER_FILE, which drops its end.
    missing = [c["id"] for c in ALL_CASES for e in c.get("evidence", []) if not holds(e, sections)]
    assert missing == []


def test_only_unanswerable_questions_have_no_evidence():
    assert {c["expect"] for c in ALL_CASES if not c.get("evidence")} == {"not_found"}


def test_the_context_is_split_back_into_its_sources():
    context = "[Source: a.txt | Page 1]\nfirst\nline\n\n[Source: b.csv | Page 2]\nsecond\n"
    assert [(n, one_line(t).strip()) for n, t in context_sections(context)] == [("a.txt", "first line"), ("b.csv", "second")]


def test_evidence_must_come_from_the_right_file():
    evidence = {"file": "a.txt", "text": r"30 days"}
    assert holds(evidence, [("a.txt", "within 30\ndays")])
    assert not holds(evidence, [("b.txt", "within 30 days")])
