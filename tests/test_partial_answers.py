"""
Tests for answers that cover part of a question and say "Not found in the
document." for the rest.

Bug: the phrase anywhere in an answer refused the whole answer, so "The
contract renews on 14 March 2027. The penalty fee is Not found in the
document." reached the user as just "Not found in the document." The prompt
asks for that wording, so any two-part question with one gap could hit it.
"""

import pytest

import agents.loop as loop
from agents.reflection import answered_part, reflect
from agents.validator import validate
from config import GROQ_STRONG

CITE = "[Source: terms and fees.txt, page 1]"
QUERY = "When does the Atlas contract renew and what is the penalty fee?"
CHUNKS = [{
    "chunk_id": "c1",
    "text": "The Atlas contract renews on 14 March 2027 and needs ninety days of written notice.",
    "metadata": {"filename": "terms and fees.txt", "page": 1, "chunk_index": 0},
}]
RENEWS = f"The Atlas contract renews on 14 March 2027 {CITE}"


def _reflect(answer, query=QUERY, model=GROQ_STRONG, attempt=0):
    return reflect(query, answer, CHUNKS, attempt=attempt, model_used=model)


# ── answered_part: which text is left to check ────────────────────────────────

@pytest.mark.parametrize("answer, expected", [
    ("It renews in March.", "It renews in March."),
    ("Not found in the document.", ""),
    ("**Not found in the document.**", ""),
    (f"Not found in the document. {CITE}", ""),
    ("The penalty fee is not found in the document.", ""),
    ("The names and addresses are not found in the document.", ""),
    ("The fee is not found in the document and the date is not found in the document.", ""),
    (f"{RENEWS}. The penalty fee is Not found in the document.", f"{RENEWS}."),
    (f"{RENEWS}, but the penalty fee is not found in the document.", RENEWS),
    (f"{RENEWS} and the penalty fee is not found in the document.", RENEWS),
    ("The penalty fee is not found in the document, but it renews on 14 March 2027.", "it renews on 14 March 2027."),
    (f"- Renewal: 14 March 2027 {CITE}\n- Penalty fee: Not found in the document.", f"- Renewal: 14 March 2027 {CITE}"),
])
def test_answered_part(answer, expected):
    assert answered_part(answer) == expected


def test_answered_part_drops_the_heading_of_an_unanswered_sub_question():
    # agents/loop.py's merged format. "1099" is the user's number, not a claim.
    merged = (f"**When does Atlas renew?**\n{RENEWS}\n\n"
              "**What was the total on invoice 1099?**\nNot found in the document.\n\n"
              "**Who approved it?**\nCould not answer this step because it depends on step 2, "
              "which was not found in the documents.")
    assert answered_part(merged) == f"**When does Atlas renew?**\n{RENEWS}"


# ── reflect ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("answer", [
    f"{RENEWS}. The penalty fee is Not found in the document.",
    f"{RENEWS}, but the penalty fee is not found in the document.",
    f"- Renewal: 14 March 2027 {CITE}\n- Penalty fee: Not found in the document.",
    f"Not found in the document. {RENEWS}.",
    "The renewal is 14 March 2027. The penalty fee is not found in the document.",
])
def test_a_partial_answer_is_accepted(answer):
    decision = _reflect(answer)
    assert decision["valid"], decision["reason"]
    assert decision["confidence"] > 0


@pytest.mark.parametrize("answer", [
    "Not found in the document.",
    "The penalty fee is not found in the document.",
    "I'm sorry. Not found in the document.",
    "The document does not mention the penalty fee. Not found in the document.",
    "Not found in the document. The context only covers the contract and its written notice.",
    "**Not found in the document.** The context only covers the contract and its written notice.",
    f"Not found in the document {CITE}. The context only covers the contract's written notice.",
    "The names and addresses are not found in the document.",
])
def test_an_answer_that_only_says_not_found_is_still_refused(answer):
    assert _reflect(answer)["reason"] == "explicit_not_found"


def test_a_made_up_number_in_the_answered_part_is_still_rejected():
    answer = "The Atlas contract renews on 14 March 2031. The penalty fee is not found in the document."
    assert _reflect(answer)["reason"] == "ungrounded_numbers_strong_model_failed"
    assert _reflect(answer, model="fast-model")["reason"] == "ungrounded_numbers"


# ── validator ─────────────────────────────────────────────────────────────────

def test_validator_checks_the_answered_part():
    # "not found" anywhere used to skip the validator, invented numbers included.
    gap = " The penalty fee is Not found in the document."
    assert validate(RENEWS + "." + gap, CHUNKS)["flagged"] is False
    assert "ungrounded_numbers" in validate("The Atlas contract renews on 14 March 2031." + gap, CHUNKS)["reason"]


def test_validator_does_not_flag_a_plain_refusal():
    assert validate("Not found in the document.", [])["reason"] == "not_found_response"
    merged = ("**What was the total on invoice 1099?**\nNot found in the document.\n\n"
              "**Who approved it**\nNot found in the document.")
    assert validate(merged, [])["flagged"] is False


# ── the whole loop ────────────────────────────────────────────────────────────

def _run_loop(monkeypatch, answer, judge=None):
    """run_reflection_loop with retrieval and the model faked, everything else real."""
    monkeypatch.setattr(loop, "should_decompose", lambda q: False)
    monkeypatch.setattr(loop.semantic_cache, "lookup", lambda q: None)
    monkeypatch.setattr(loop.semantic_cache, "store", lambda q, r: None)
    monkeypatch.setattr(loop, "hybrid_retrieve", lambda q, store, top_k: [{**CHUNKS[0], "score": 0.03}])
    monkeypatch.setattr(loop, "rerank", lambda results, query, final_k: results)
    monkeypatch.setattr(loop, "optimize_context", lambda chunks, query, top_k: chunks)
    monkeypatch.setattr(loop, "call_groq", lambda model, prompt, query: answer)
    monkeypatch.setattr(loop, "judge_faithfulness", judge or (lambda *a: {"faithful": True, "reason": "judge_pass"}))
    return loop.run_reflection_loop(QUERY, store=None, intent="qa")


def test_the_user_gets_the_answered_part_and_its_sources(monkeypatch):
    answer = f"{RENEWS}. The penalty fee is Not found in the document."
    result = _run_loop(monkeypatch, answer)
    assert result["answer"] == answer
    assert result["reflection_reason"] == "passed_all_checks"
    assert [c["chunk_id"] for c in result["chunks"]] == ["c1"]


def test_a_plain_refusal_still_returns_no_sources(monkeypatch):
    # frontend/src/evidence.js tells a refusal from a partial answer by this.
    result = _run_loop(monkeypatch, "The penalty fee is not found in the document.")
    assert result["answer"] == "Not found in the document." and result["chunks"] == []


def test_the_judge_is_not_asked_to_support_the_missing_part(monkeypatch):
    judged = []
    monkeypatch.setattr(loop, "JUDGE_CONFIDENCE_THRESHOLD", 1.1)   # always consult the judge
    _run_loop(monkeypatch, f"{RENEWS}. The penalty fee is Not found in the document.",
              judge=lambda q, answer, chunks: judged.append(answer) or {"faithful": True, "reason": "judge_pass"})
    assert judged == [f"{RENEWS}."]
