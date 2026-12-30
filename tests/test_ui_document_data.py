"""Tests for the two things the web page needs about each document: the opening
text /docs-loaded returns (it draws the document's real first page) and the file
each /suggestions question is about.

No Postgres and no model: the store is filled directly, and TestClient is used
without `with`, so the app's startup (which connects to the database) never runs."""

import pytest
from fastapi.testclient import TestClient

import main
from ingestion.chunker import chunk_document
from retrieval.reranker import deduplicate
from retrieval.store import PREVIEW_CHARS, MultiDocStore, opening_text

LEAVE = "Leave policy\n\nFull-time staff get 24 days of paid leave a year."
LOTS = "\n\n".join(f"Section {i}\n\n" + f"Sentence number {i} of the handbook. " * 60 for i in range(1, 8))


@pytest.fixture()
def store(monkeypatch):
    monkeypatch.setattr(MultiDocStore, "_trigger_embedding_precompute", lambda self, chunks: None)
    fresh = MultiDocStore()
    monkeypatch.setattr(main, "store", fresh)
    monkeypatch.setattr(main, "_suggestions_cache", {"fingerprint": None, "result": None})
    main.limiter.reset()
    return fresh


def add(store, filename, text, file_id):
    chunks = chunk_document([{"page": 1, "text": text}], file_id, filename, "txt")
    assert store.add_file(file_id, filename, f"hash-{file_id}", chunks) == (file_id, "ok")
    return chunks


# ── Opening text ──────────────────────────────────────────────────────────────

def test_docs_loaded_returns_the_first_lines_of_each_document(store):
    add(store, "leave.txt", LEAVE, "f1")

    listed = TestClient(main.app).get("/docs-loaded").json()["files"]

    assert listed[0]["preview"].startswith("Leave policy")
    assert "24 days of paid leave" in listed[0]["preview"]


def test_opening_text_is_the_same_whatever_order_the_passages_come_back_in(store):
    # Postgres returns a file's chunks in no promised order after a restart.
    chunks = add(store, "handbook.txt", LOTS, "f10")
    assert len(chunks) > 10   # so "c10" has to sort after "c2"

    assert opening_text("f10", chunks[::-1]) == opening_text("f10", chunks)
    assert opening_text("f10", chunks).startswith("Section 1")


def test_opening_text_is_short_and_ends_on_a_whole_word(store):
    text = opening_text("f1", add(store, "handbook.txt", LOTS, "f1"))

    assert len(text) <= PREVIEW_CHARS + 1
    assert text.endswith("…")
    assert text[:-1].split()[-1] in LOTS.split()


def test_opening_text_of_a_document_without_passages_is_empty():
    assert opening_text("f1", []) == ""


def test_docs_loaded_returns_the_page_a_detailed_reading_has_reached(store, monkeypatch):
    chunks = chunk_document([{"page": n, "text": f"Chapter {n}\n\nWhat page {n} is about."} for n in (1, 2, 3)],
                            "f1", "book.pdf", "pdf")
    store.add_file("f1", "book.pdf", "hash-f1", chunks)
    job = {"state": "reading", "progress": [2, 3]}
    monkeypatch.setattr(main.docling_jobs, "public_state", lambda record: job)
    client = TestClient(main.app)

    def shown():
        return client.get("/docs-loaded").json()["files"][0]["reading_page"]

    assert shown()["page"] == 2
    assert "What page 2 is about." in shown()["text"] and "page 1" not in shown()["text"]

    job["progress"] = [9, 9]        # a page without text: a picture, or past the stored ones
    assert shown() == {"page": 9, "text": ""}
    job["progress"] = None          # started, no page finished yet
    assert shown() is None
    job.update(state="done")
    assert shown() is None


# ── Which document a suggested question is about ──────────────────────────────

TOPICS = '[{"label": "Leave", "prompts": ["How many days?", "Who is the vendor?", "Unrelated?", "Broken?"]}]'


def test_suggestions_name_the_document_that_answers_each_question(store, monkeypatch):
    add(store, "leave.txt", LEAVE, "f1")
    found = {
        "How many days?": [{"text": "24 days", "reranker_score": 9.0, "metadata": {"filename": "leave.txt"}},
                           {"text": "other", "reranker_score": 1.0, "metadata": {"filename": "other.txt"}}],
        "Who is the vendor?": [{"text": "a passage with no file name", "reranker_score": 9.0}],
        "Unrelated?": [{"text": "x", "reranker_score": -99.0, "metadata": {"filename": "leave.txt"}}],
    }
    monkeypatch.setattr(main, "call_groq", lambda *a: TOPICS)
    monkeypatch.setattr("retrieval.search.hybrid_retrieve", lambda q, s, top_k=5: found[q])   # "Broken?" raises
    monkeypatch.setattr("retrieval.reranker.rerank", lambda results, query="", final_k=5: results)

    topic = TestClient(main.app).get("/suggestions").json()["topics"][0]

    # The question the documents can't answer is dropped from both lists, and a
    # document is only named when the search really found one.
    assert topic["prompts"] == ["How many days?", "Who is the vendor?", "Broken?"]
    assert topic["files"] == ["leave.txt", None, None]


def test_suggestions_name_every_version_of_a_document_that_answers(store, monkeypatch):
    # Two versions of one file: the reranker drops the second identical passage,
    # so every question went to the first and the other seemed to have none.
    add(store, "leave.txt", LEAVE, "f1")

    def passage(filename, text, score):
        return {"text": text, "ce": score, "metadata": {"filename": filename}}

    def rerank(results, query="", final_k=5):
        return [{**c, "reranker_score": c["ce"]} for c in deduplicate(results)][:final_k]

    found = [passage("leave.txt", "24 days", 6.0), passage("leave v2.txt", "24 days", 6.0),
             passage("vendors.txt", "Acme", 1.0)]
    monkeypatch.setattr(main, "call_groq", lambda *a: '[{"label": "Leave", "prompts": ["How many days?"]}]')
    monkeypatch.setattr("retrieval.search.hybrid_retrieve", lambda q, s, top_k=5: found)
    monkeypatch.setattr("retrieval.reranker.rerank", rerank)

    topic = TestClient(main.app).get("/suggestions").json()["topics"][0]

    assert topic["files"] == ["leave.txt"]
    assert topic["also"] == [["leave v2.txt"]]
