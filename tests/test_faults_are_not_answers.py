"""
A fault must be reported as a fault, never as a statement about the documents.

Any crash inside the answer loop, and a missing API key, ended as "Not found in
the document". A rejected API key said "try again in a few minutes", which
never helps. (A wrong model name: tests/test_model_not_available.py.)
"""

import httpx
import pytest
from groq import AuthenticationError, RateLimitError

import agents.loop as loop
import agents.worker as worker
from agents.worker import SERVICE_UNAVAILABLE_ANSWER, call_groq
from eval.answer_grading import is_not_found, is_unavailable
from llm.groq_manager import ApiKeyProblem, GroqKeyManager

ANSWER = "It costs 500."


def _status_error(cls, status, message):
    response = httpx.Response(status, request=httpx.Request("POST", "https://api.groq.com/x"))
    return cls(message, response=response, body={"error": {"message": message}})


WRONG_KEY = _status_error(AuthenticationError, 401, "Invalid API Key")
DAILY_LIMIT = _status_error(RateLimitError, 429, "Please try again in 20m0s.")


def _keys(monkeypatch, replies):
    """*replies*: key -> its reply, or the error it raises. Returns the keys used."""
    used = []

    class Manager(GroqKeyManager):
        def get_client(self):
            key = self.get_key()

            def create(**kwargs):
                used.append(key)
                if isinstance(replies[key], Exception):
                    raise replies[key]
                message = type("M", (), {"content": replies[key]})
                choice = type("C", (), {"message": message, "finish_reason": "stop"})
                return type("R", (), {"choices": [choice]})

            completions = type("Completions", (), {"create": staticmethod(create)})
            return key, type("Client", (), {"chat": type("Chat", (), {"completions": completions})})

    monkeypatch.setattr(worker, "groq_manager", Manager(list(replies)))
    monkeypatch.setattr(worker, "_limited_until", {})
    return used


# ── call_groq ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("keys", [["a"], ["a", "b"]])
def test_keys_that_are_all_rejected_are_a_key_problem(monkeypatch, keys):
    used = _keys(monkeypatch, {key: WRONG_KEY for key in keys})
    with pytest.raises(ApiKeyProblem):
        call_groq("m", "prompt", "q")
    assert used == keys                # each key once, no pointless retries


def test_one_rejected_key_does_not_stop_the_others(monkeypatch):
    _keys(monkeypatch, {"a": WRONG_KEY, "b": ANSWER})
    assert call_groq("m", "prompt", "q") == ANSWER


def test_a_working_key_that_is_out_of_requests_is_still_an_outage(monkeypatch):
    # Waiting does help here, so "try again" is the right message.
    _keys(monkeypatch, {"a": WRONG_KEY, "b": DAILY_LIMIT})
    assert call_groq("m", "prompt", "q") == SERVICE_UNAVAILABLE_ANSWER


# ── The loop ──────────────────────────────────────────────────────────────────

def _run(monkeypatch, attempts):
    """Run the loop over scripted attempts (an exception is raised); return (result, cached)."""
    cached, queue = [], list(attempts)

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


def _is_fault(result, reason):
    assert result["reflection_reason"] == reason and reason in loop.NO_ANSWER_REASONS
    assert "not an answer about your documents" in result["answer"]
    assert not is_not_found(result["answer"])
    assert result["chunks"] == [] and result["confidence"] == 0.0


def test_a_crash_is_reported_as_a_crash(monkeypatch, capsys):
    result, cached = _run(monkeypatch, [KeyError("chunk_index")])
    _is_fault(result, "error")
    assert "chunk_index" not in result["answer"]          # details go to the log only
    assert "Traceback" in capsys.readouterr().err
    assert cached == []


def test_a_key_problem_is_reported_as_a_setup_problem(monkeypatch):
    result, cached = _run(monkeypatch, [ApiKeyProblem("No Groq API key configured.")])
    _is_fault(result, "api_key_problem")
    assert "GROQ_API_KEY" in result["answer"]
    assert not is_unavailable(result["answer"])           # the eval would wait and retry
    assert cached == []


def test_a_not_found_whose_second_look_crashed_is_not_confirmed(monkeypatch):
    first = {
        "answer": "Not found in the document.", "chunks": [], "model_used": "m", "attempts": 1,
        "reflected": False, "reflection_reason": "explicit_not_found", "confidence": 0.0,
        "search_queries": [], "failure_type": "RETRIEVAL_FAILURE", "retrieval_latency_ms": 0,
        "reranker_scores": [6.0], "tokens_used": 0,
        "_decision": {"valid": False, "confidence": 0.0, "reason": "explicit_not_found",
                      "decision": "hard_refuse", "failure_type": "RETRIEVAL_FAILURE"},
    }
    result, _ = _run(monkeypatch, [first, OSError("search index is broken")])
    _is_fault(result, "error")


def test_a_real_not_found_is_unchanged(monkeypatch):
    monkeypatch.setattr(loop, "apply_healing", lambda state, action: None)
    result, _ = _run(monkeypatch, [None] * loop.MAX_ATTEMPTS)     # search found nothing
    assert result["answer"] == "Not found in the document."


@pytest.mark.parametrize("fault, reason", [
    (loop._crash_result, "error"), (loop._api_key_problem_result, "api_key_problem"),
])
def test_a_chained_question_stops_at_a_fault(monkeypatch, fault, reason):
    calls = []

    def fake_loop(query, *args, **kwargs):
        calls.append(query)
        return fault(0, [query])

    monkeypatch.setattr(loop, "run_reflection_loop", fake_loop)
    _is_fault(loop._run_decomposed(["Which disk?", "What zone must {1} be in?"], None, "qa", None), reason)
    assert calls == ["Which disk?"]
