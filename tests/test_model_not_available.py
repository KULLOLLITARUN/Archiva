"""
A wrong or retired model name must not be reported as "Not found in the document".

call_groq() raises when Groq doesn't have the model. The loop caught that like
any crash and fell through to "Not found", so one typo in .env made every
question look unanswerable, and blamed the documents for it.
"""

from types import SimpleNamespace

import httpx
import pytest
from groq import APIStatusError

import agents.loop as loop
import eval.run_answer_eval as answer_eval
from agents.worker import SERVICE_UNAVAILABLE_ANSWER, is_model_error
from config import GROQ_FAST, GROQ_STRONG
from eval.answer_grading import is_not_found

TEXT = "Northwind Systems licences cost $42,000 per year, paid every January."
ANSWER = "Northwind Systems licences cost $42,000 per year. [Source: v.txt, page 1]"
QUERY = "What do Northwind Systems licences cost per year?"


def _error(status, code):
    response = httpx.Response(status, request=httpx.Request("POST", "https://api.groq.com/x"))
    return APIStatusError(code, response=response, body={"error": {"code": code}})


MISSING, RETIRED = _error(404, "model_not_found"), _error(400, "model_decommissioned")


def _setup(monkeypatch, replies, score=6.0, force_model=None):
    """*replies*: model -> its reply, or the error it raises."""
    asked, stored = [], []

    def fake_call(model, prompt, query):
        asked.append(model)
        if isinstance(replies[model], Exception):
            raise replies[model]
        return replies[model]

    chunk = {"chunk_id": "c1", "file_id": "f1", "text": TEXT,
             "metadata": {"filename": "v.txt", "page": 1, "chunk_index": 0,
                          "parent_id": "p1", "parent_text": TEXT}, "score": 0.9, "reranker_score": score}
    monkeypatch.setattr(loop, "should_decompose", lambda q: False)
    monkeypatch.setattr(loop.semantic_cache, "lookup", lambda q: None)
    monkeypatch.setattr(loop.semantic_cache, "store", lambda q, r: stored.append(q))
    monkeypatch.setattr(loop, "hybrid_retrieve", lambda q, store, top_k: [dict(chunk)])
    monkeypatch.setattr(loop, "rerank", lambda results, query, final_k: results)
    monkeypatch.setattr(loop, "call_groq", fake_call)
    monkeypatch.setattr(loop, "is_rate_limited", lambda model: False)
    monkeypatch.setattr(loop, "judge_faithfulness", lambda *a: {"faithful": True, "reason": "judge_pass"})
    ask = lambda: loop.run_reflection_loop(QUERY, store=None, intent="qa", force_model=force_model)
    return ask, asked, stored


def _is_setup_problem(result, model):
    assert result["reflection_reason"] == "model_unavailable"
    assert result["failure_type"] == "MODEL_UNAVAILABLE"
    assert model in result["answer"] and "not an answer about your documents" in result["answer"]
    assert not is_not_found(result["answer"])
    assert result["chunks"] == []


@pytest.mark.parametrize("error", [MISSING, RETIRED])
def test_no_model_available_is_reported_as_a_setup_problem(monkeypatch, error):
    ask, asked, stored = _setup(monkeypatch, {GROQ_FAST: error, GROQ_STRONG: error})
    _is_setup_problem(ask(), GROQ_STRONG)
    assert asked == [GROQ_FAST, GROQ_STRONG]      # each asked once, no pointless retries
    assert stored == []                           # correcting the setting must take effect


@pytest.mark.parametrize("score, wrong, right", [(6.0, GROQ_FAST, GROQ_STRONG), (-4.0, GROQ_STRONG, GROQ_FAST)])
def test_the_other_model_answers_when_only_one_name_is_wrong(monkeypatch, score, wrong, right):
    ask, asked, _ = _setup(monkeypatch, {wrong: MISSING, right: ANSWER}, score)
    result = ask()
    assert result["answer"] == ANSWER and result["model_used"] == right
    assert asked == [wrong, right]


def test_a_pinned_model_is_never_swapped(monkeypatch):
    ask, asked, _ = _setup(monkeypatch, {GROQ_FAST: MISSING, GROQ_STRONG: ANSWER}, force_model=GROQ_FAST)
    _is_setup_problem(ask(), GROQ_FAST)
    assert asked == [GROQ_FAST]


def test_a_missing_strong_model_is_reported_when_a_second_look_needs_it(monkeypatch):
    # The fast model says "not found" although the text matches well; the strong
    # model was to check that, so "not found" isn't settled.
    ask, asked, _ = _setup(monkeypatch, {GROQ_FAST: "Not found in the document.", GROQ_STRONG: MISSING})
    _is_setup_problem(ask(), GROQ_STRONG)
    assert asked == [GROQ_FAST, GROQ_STRONG]


def test_an_outage_of_the_other_model_is_still_an_outage(monkeypatch):
    ask, asked, _ = _setup(monkeypatch, {GROQ_FAST: MISSING, GROQ_STRONG: SERVICE_UNAVAILABLE_ANSWER})
    assert ask()["reflection_reason"] == "provider_unavailable"
    assert asked == [GROQ_FAST, GROQ_STRONG]


def test_a_chained_question_stops_at_the_missing_model(monkeypatch):
    calls = []

    def fake_loop(query, *args, **kwargs):
        calls.append(query)
        return loop._model_unavailable_result("some-model", 0, [query])

    monkeypatch.setattr(loop, "run_reflection_loop", fake_loop)
    result = loop._run_decomposed(["Which disk?", "What zone must {1} be in?"], None, "qa", None)
    _is_setup_problem(result, "some-model")
    assert calls == ["Which disk?"]


def test_only_model_errors_count_as_one():
    assert is_model_error(MISSING) and is_model_error(RETIRED)
    assert not is_model_error(_error(500, "internal_error"))
    assert not is_model_error(_error(401, "invalid_api_key"))
    assert not is_model_error(ValueError("model_not_found"))


def test_the_answer_eval_does_not_wait_or_grade_a_missing_model(monkeypatch):
    waits = []
    monkeypatch.setattr(answer_eval.time, "sleep", waits.append)
    monkeypatch.setattr(loop, "run_reflection_loop", lambda *a, **k: loop._model_unavailable_result("some-model", 0, []))
    monkeypatch.setattr("agents.safety.safety_check", lambda q: {"safe": True})
    meter = SimpleNamespace(reset=lambda: None, prompt=0, completion=0, calls=0)
    record = answer_eval.run_case({"id": "x", "category": "c", "question": QUERY}, None, meter)
    assert record["status"] == "error" and "model_unavailable" in record["reasons"][0]
    assert waits == []
