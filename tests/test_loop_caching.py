"""
Tests for what agents/loop.py caches, and what it reports, when a retry crashes.

Bug: when an attempt crashed, the loop returned the previous attempt's answer
AND cached it. That answer is normally one the checks had just rejected (the
crash happened on its retry), so a bad answer was served again, without any
check, to every later request for the same question.

It could also be returned as "passed_all_checks", which the UI shows as
"Grounded answer": the judge and the confidence floor reject an answer after
the checks passed, and neither recorded that on the answer.
"""

import agents.loop as loop

REJECTED = {"valid": False, "confidence": 0.0, "reason": "ungrounded_numbers",
            "decision": "retry_model", "failure_type": "HALLUCINATION"}
ACCEPTED = {"valid": True, "confidence": 0.9, "reason": "passed_all_checks",
            "decision": "accept", "failure_type": "UNKNOWN"}


def _result(answer, decision):
    return {
        "answer": answer, "chunks": [{"chunk_id": "c1", "text": "t"}], "model_used": "m",
        "attempts": 1, "reflected": False, "reflection_reason": decision["reason"],
        "confidence": decision["confidence"], "search_queries": [], "failure_type": decision["failure_type"],
        "retrieval_latency_ms": 0, "reranker_scores": [], "tokens_used": 0, "_decision": dict(decision),
    }


def _run(monkeypatch, attempts):
    """Run the loop over scripted attempts (an exception is raised); return (result, cached answers)."""
    cached = []
    queue = list(attempts)

    def fake_attempt(*args):
        step = queue.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    monkeypatch.setattr(loop, "should_decompose", lambda q: False)
    monkeypatch.setattr(loop.semantic_cache, "lookup", lambda q: None)
    monkeypatch.setattr(loop.semantic_cache, "store", lambda q, r: cached.append(r["answer"]))
    monkeypatch.setattr(loop, "_single_attempt", fake_attempt)
    return loop.run_reflection_loop("a question", store=None, intent="qa"), cached


def test_a_rejected_answer_is_not_cached_when_its_retry_crashes(monkeypatch):
    result, cached = _run(monkeypatch, [_result("It costs 999.", REJECTED), RuntimeError("model_not_found")])
    assert result["answer"] == "It costs 999."
    assert cached == []


def test_an_accepted_answer_is_cached(monkeypatch):
    _, cached = _run(monkeypatch, [_result("It costs 500.", ACCEPTED)])
    assert cached == ["It costs 500."]


def test_a_judge_rejected_answer_is_not_reported_as_passed_when_its_retry_crashes(monkeypatch):
    unsure = {**ACCEPTED, "confidence": 0.5}   # low enough for the judge to look at it
    monkeypatch.setattr(loop, "judge_faithfulness", lambda *a: {"faithful": False, "reason": "judge_fail"})
    result, cached = _run(monkeypatch, [_result("It costs 999.", unsure), RuntimeError("model_not_found")])
    assert (result["reflection_reason"], result["failure_type"], result["confidence"]) == ("judge_fail", "HALLUCINATION", 0.0)
    assert cached == []


def test_a_low_confidence_answer_is_not_reported_as_passed_when_its_retry_crashes(monkeypatch):
    unsure = {**ACCEPTED, "confidence": 0.25}
    result, cached = _run(monkeypatch, [_result("It costs 500.", unsure), RuntimeError("model_not_found")])
    assert result["reflection_reason"] == "low_confidence"
    assert cached == []


def test_a_retry_that_passes_is_still_reported_as_passed(monkeypatch):
    monkeypatch.setattr(loop, "judge_faithfulness", lambda *a: {"faithful": False, "reason": "judge_fail"})
    result, cached = _run(monkeypatch, [_result("It costs 999.", {**ACCEPTED, "confidence": 0.5}),
                                        _result("It costs 500.", ACCEPTED)])
    assert result["reflection_reason"] == "passed_all_checks"
    assert cached == ["It costs 500."]
