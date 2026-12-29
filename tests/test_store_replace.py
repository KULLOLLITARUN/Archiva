"""Tests for MultiDocStore.replace_chunks(): a better reading of a file already there."""

import pytest

import retrieval.store as store_module
from retrieval.store import MultiDocStore


@pytest.fixture(autouse=True)
def _no_background_embeddings(monkeypatch):
    monkeypatch.setattr(store_module.MultiDocStore, "_trigger_embedding_precompute", lambda self, chunks: None)


def _chunks(file_id, *texts):
    return [{"chunk_id": f"{file_id}_p1_c{i}", "text": t,
             "metadata": {"file_id": file_id, "page": 1, "content_hash": t}} for i, t in enumerate(texts)]


@pytest.fixture
def store():
    s = MultiDocStore()
    s.add_file("a", "a.pdf", "ha", _chunks("a", "old words", "more words"), "pdf", uploaded_at="2026-01-01")
    s.add_file("b", "b.pdf", "hb", _chunks("b", "other file"), "pdf", uploaded_at="2026-01-02")
    return s


def test_only_that_files_passages_change(store):
    assert store.replace_chunks("a", _chunks("a", "new table")) is True
    assert sorted(c["text"] for c in store.chunks) == ["new table", "other file"]
    assert store.get_chunk_hashes() == {"new table", "other file"}
    assert len(store.get_bm25_index().doc_len) == 2      # search sees the new passages


def test_the_record_keeps_its_place_and_upload_time(store):
    store.replace_chunks("a", _chunks("a", "new table"))
    assert list(store.files) == ["a", "b"]
    a = store.files["a"]
    assert (a["chunk_count"], a["preview"], a["uploaded_at"]) == (1, "new table", "2026-01-01")
    assert store.file_hash_map == {"ha": "a", "hb": "b"}


def test_no_room_changes_nothing(store, monkeypatch):
    monkeypatch.setattr(store_module, "MAX_TOTAL_CHUNKS", 3)
    assert store.replace_chunks("a", _chunks("a", "1", "2", "3")) is False
    assert [c["text"] for c in store.get_file_chunks("a")] == ["old words", "more words"]
    assert store.files["a"]["chunk_count"] == 2
