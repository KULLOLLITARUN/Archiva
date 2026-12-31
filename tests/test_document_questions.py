"""The "Get questions" button: GET /suggestions?file_id=..., and what it says
when the AI service fails. No Postgres, no models and no Groq: the store is
filled directly, and the model and reranker are faked."""

import json

import pytest
from fastapi.testclient import TestClient

import main
from agents.worker import SERVICE_UNAVAILABLE_ANSWER
from ingestion.chunker import chunk_document
from llm.groq_manager import ApiKeyProblem
from retrieval.store import MultiDocStore


def cards(*prompts):
    return json.dumps([{"label": "Topic", "prompts": list(prompts)}])


@pytest.fixture()
def store(monkeypatch):
    monkeypatch.setattr(MultiDocStore, "_trigger_embedding_precompute", lambda self, chunks: None)
    fresh = MultiDocStore()
    for file_id, name, text in [("f1", "leave.txt", "Full-time staff get 24 days of paid leave."),
                                ("f2", "vendors.txt", "Acme supplies the pallet wrapper.")]:
        fresh.add_file(file_id, name, f"hash-{file_id}",
                       chunk_document([{"page": 1, "text": text}], file_id, name, "txt"))
    monkeypatch.setattr(main, "store", fresh)
    monkeypatch.setattr(main, "_suggestions_cache", {"fingerprint": None, "result": None})
    monkeypatch.setattr(main, "_document_questions", {})
    main.limiter.reset()
    return fresh


@pytest.fixture()
def searched(monkeypatch):
    """A search that finds every question answerable; records the files it was limited to."""
    scopes = []

    def retrieve(question, store, top_k=5, file_ids=None):
        scopes.append(file_ids)
        score = -99.0 if question == "Unanswerable?" else 9.0
        return [{"text": "x", "reranker_score": score, "metadata": {"filename": "leave.txt"}}]

    monkeypatch.setattr("retrieval.search.hybrid_retrieve", retrieve)
    monkeypatch.setattr("retrieval.reranker.rerank", lambda results, query="", final_k=5: results)
    return scopes


def model(monkeypatch, *replies):
    """Fake call_groq() giving *replies* in turn; returns the (model, prompt) pairs asked."""
    asked, left = [], list(replies)

    def fake(model_id, prompt, query):
        asked.append((model_id, prompt))
        reply = left.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(main, "call_groq", fake)
    return asked


def get(file_id=None):
    return TestClient(main.app).get("/suggestions", params={"file_id": file_id} if file_id else {}).json()


def test_uses_and_searches_only_that_document(store, searched, monkeypatch):
    asked = model(monkeypatch, cards("How many days?", "Unanswerable?"))

    data = get("f1")

    assert data["generated"] is True
    assert data["topics"][0]["prompts"] == ["How many days?"]
    assert data["topics"][0]["files"] == ["leave.txt"]
    assert "24 days" in asked[0][1] and "Acme" not in asked[0][1]
    assert searched == [["f1"], ["f1"]]


def test_asks_for_different_questions_the_second_time_and_keeps_both(store, searched, monkeypatch):
    asked = model(monkeypatch, cards("How many days?"), cards("how many days?", "Who gets leave?"),
                  cards())

    get("f1")
    second = get("f1")
    everything = get()      # what a reload of the page gets; its own model call fails to find any

    assert "Already offered" in asked[1][1] and "- How many days?" in asked[1][1]
    assert second["topics"][0]["prompts"] == ["Who gets leave?"]
    assert [p for t in everything["topics"] for p in t["prompts"]] == ["How many days?", "Who gets leave?"]


def test_forgets_a_deleted_document_s_questions(store, searched, monkeypatch):
    model(monkeypatch, cards("How many days?"), cards())
    get("f1")

    store.delete_file("f1")

    assert get()["topics"] == []


def test_asks_the_second_model_when_the_first_gives_up(store, searched, monkeypatch):
    asked = model(monkeypatch, SERVICE_UNAVAILABLE_ANSWER, cards("How many days?"))

    assert get("f1")["generated"] is True
    assert [m for m, _ in asked] == [main.GROQ_QWEN, main.GROQ_STRONG]


@pytest.mark.parametrize("limited, reason", [(True, "usage limit"), (False, "could not be reached")])
def test_says_why_when_both_models_give_up(store, monkeypatch, limited, reason):
    model(monkeypatch, SERVICE_UNAVAILABLE_ANSWER, SERVICE_UNAVAILABLE_ANSWER)
    monkeypatch.setattr(main, "is_rate_limited", lambda model_id: limited)

    data = get("f1")

    assert data["generated"] is False and reason in data["message"]


def test_a_rejected_key_is_not_tried_on_the_second_model(store, monkeypatch):
    asked = model(monkeypatch, ApiKeyProblem("The AI provider did not accept the API key."))

    assert get("f1")["message"] == "The AI provider did not accept the API key."
    assert len(asked) == 1


def test_an_error_s_own_text_is_not_shown(store, monkeypatch):
    model(monkeypatch, RuntimeError("secret detail"), "not json")

    message = get("f1")["message"]

    assert message == "The AI service sent a reply that could not be read."


def test_says_when_nothing_written_can_be_answered(store, searched, monkeypatch):
    model(monkeypatch, cards("Unanswerable?"))

    assert "could be answered" in get("f1")["message"]


def test_says_when_the_document_is_gone(store):
    assert "no longer in the library" in get("nope")["message"]
