"""Tests for agents/judge.py — optional LLM faithfulness judge.
Called only as a second-pass check on borderline-confidence answers;
must never raise, and must fail open (faithful=True) on any error."""

import pytest

import agents.judge as judge
from agents.judge import judge_faithfulness
from config import GROQ_FAST, GROQ_STRONG


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _FakeCompletions:
    def __init__(self, content=None, exc=None):
        self._content = content
        self._exc = exc

    def create(self, **kwargs):
        if self._exc:
            raise self._exc
        return _FakeResponse(self._content)


class _FakeChat:
    def __init__(self, content=None, exc=None):
        self.completions = _FakeCompletions(content, exc)


class _FakeClient:
    def __init__(self, content=None, exc=None):
        self.chat = _FakeChat(content, exc)


def _mock_llm(monkeypatch, content=None, exc=None):
    monkeypatch.setattr(
        judge.groq_manager, "get_client",
        lambda: ("fake-key", _FakeClient(content, exc)),
    )


def test_judge_faithfulness_true_on_yes(monkeypatch):
    _mock_llm(monkeypatch, content="YES")
    result = judge_faithfulness("q", "the notice period is 30 days", "30 days notice")
    assert result == {"faithful": True, "reason": "judge_pass"}


def test_judge_faithfulness_false_on_no(monkeypatch):
    _mock_llm(monkeypatch, content="NO")
    result = judge_faithfulness("q", "some ungrounded claim", "unrelated text")
    assert result == {"faithful": False, "reason": "judge_fail"}


def test_judge_faithfulness_tolerates_extra_whitespace_and_case(monkeypatch):
    _mock_llm(monkeypatch, content="  yes  ")
    result = judge_faithfulness("q", "a", "b")
    assert result["faithful"] is True


def test_judge_faithfulness_fails_open_on_llm_error(monkeypatch):
    _mock_llm(monkeypatch, exc=RuntimeError("groq down"))
    result = judge_faithfulness("q", "a", "b")
    assert result == {"faithful": True, "reason": "judge_error"}


# ── What the judge is shown ───────────────────────────────────────────────────

def _record_request(monkeypatch):
    sent = {}

    class _Completions:
        def create(self, **kwargs):
            sent.update(kwargs)
            return _FakeResponse("YES")

    client = type("Client", (), {"chat": type("Chat", (), {"completions": _Completions()})()})()
    monkeypatch.setattr(judge.groq_manager, "get_client", lambda: ("fake-key", client))
    return sent


def test_the_judge_reads_the_whole_context_and_the_whole_answer(monkeypatch):
    # It used to get the first 800 characters of the sources and 400 of the
    # answer, so support (or an invention) further on was never looked at.
    sent = _record_request(monkeypatch)
    context = "filler " * 2000 + "The deposit is 750 euros."
    answer = "Some detail. " * 100 + "The deposit is 750 euros."
    judge_faithfulness("q", answer, context)
    prompt = sent["messages"][1]["content"]
    assert context in prompt and answer in prompt


@pytest.mark.parametrize("answered_by, checked_by", [
    (GROQ_FAST, GROQ_STRONG), (GROQ_STRONG, GROQ_FAST), ("some-pinned-model", GROQ_FAST),
])
def test_the_answer_is_checked_by_a_different_model(monkeypatch, answered_by, checked_by):
    sent = _record_request(monkeypatch)
    judge_faithfulness("q", "a", "c", answered_by)
    assert sent["model"] == checked_by
