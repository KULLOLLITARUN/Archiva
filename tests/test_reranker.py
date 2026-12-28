"""Tests for retrieval/reranker.py — deduplication and cross-encoder
reranking with graceful score-sort fallback.

Deliberately avoids loading the real cross-encoder model (no other test
in this suite loads the ML models either): CrossEncoderReranker instances
here have their `_model`/`_available` set directly so behavior is
verified without any network/disk model load."""

import subprocess
import sys
from pathlib import Path

from retrieval.model_loading import load_local_first
from retrieval.reranker import CrossEncoderReranker, deduplicate


def _chunk(text, score=1.0):
    return {"text": text, "score": score}


# ── deduplicate ──────────────────────────────────────────────────────────────

def test_deduplicate_removes_chunks_with_same_leading_text():
    chunks = [
        _chunk("The termination clause states that either party may end..."),
        _chunk("The termination clause states that either party may end..."),
        _chunk("A completely different paragraph about pricing."),
    ]
    result = deduplicate(chunks)
    assert len(result) == 2


def test_deduplicate_preserves_order():
    chunks = [_chunk("first"), _chunk("second"), _chunk("third")]
    result = deduplicate(chunks)
    assert [c["text"] for c in result] == ["first", "second", "third"]


def test_deduplicate_is_case_and_whitespace_insensitive():
    chunks = [_chunk("  Hello World  "), _chunk("hello world")]
    assert len(deduplicate(chunks)) == 1


# ── CrossEncoderReranker fallback behavior (no model loaded) ─────────────────

def test_rerank_returns_empty_for_empty_input():
    reranker = CrossEncoderReranker()
    assert reranker.rerank(query="q", chunks=[], top_k=5) == []


def test_rerank_falls_back_to_score_sort_when_unavailable():
    reranker = CrossEncoderReranker()
    reranker._available = False  # simulate sentence-transformers missing/failed to load

    chunks = [_chunk("a"), _chunk("b"), _chunk("c")]
    result = reranker.rerank(query="q", chunks=chunks, top_k=2)
    assert result == chunks[:2]


def test_rerank_uses_model_scores_when_available():
    reranker = CrossEncoderReranker()
    reranker._available = True

    class _FakeModel:
        def predict(self, pairs):
            # Score higher for chunks whose text contains "match"
            return [1.0 if "match" in text else 0.0 for _q, text in pairs]

    reranker._model = _FakeModel()  # skip _load(); already "loaded"

    chunks = [_chunk("no relevance here"), _chunk("this is a match")]
    result = reranker.rerank(query="q", chunks=chunks, top_k=2)
    assert result[0]["text"] == "this is a match"
    assert result[0]["reranker_score"] == 1.0


def test_rerank_falls_back_on_model_predict_exception():
    reranker = CrossEncoderReranker()
    reranker._available = True

    class _BoomModel:
        def predict(self, pairs):
            raise RuntimeError("model crashed")

    reranker._model = _BoomModel()

    chunks = [_chunk("a"), _chunk("b")]
    result = reranker.rerank(query="q", chunks=chunks, top_k=2)
    assert result == chunks[:2]


# ── Startup cost ─────────────────────────────────────────────────────────────

def test_starting_the_app_does_not_load_the_ml_library():
    # Importing it takes about 8 s, and the server answers nothing until
    # main.py is imported. A fresh interpreter, because other tests may have
    # loaded it into this one already.
    code = "import sys, main; print('LOADED' if 'sentence_transformers' in sys.modules else 'NOT LOADED')"
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent.parent,
                         capture_output=True, text=True, timeout=120)
    assert out.stdout.strip().endswith("NOT LOADED"), out.stdout + out.stderr


def test_rerank_falls_back_when_the_library_cannot_be_imported(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)   # makes the import fail
    reranker = CrossEncoderReranker()
    reranker._available = True

    chunks = [_chunk("a"), _chunk("b"), _chunk("c")]
    assert reranker.rerank(query="q", chunks=chunks, top_k=2) == chunks[:2]
    assert reranker._available is False   # and it isn't tried again on every question


def test_a_model_on_disk_is_opened_without_going_online():
    calls = []
    load_local_first(lambda name, **kw: calls.append((name, kw)), "some/model")
    assert calls == [("some/model", {"local_files_only": True})]


def test_a_model_that_is_not_on_disk_is_downloaded():
    def model(name, local_files_only=False):
        if local_files_only:
            raise OSError("not in the local cache")
        return f"downloaded {name}"

    assert load_local_first(model, "some/model") == "downloaded some/model"
