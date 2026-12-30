"""Tests for ingestion/reingest.py — persisting uploaded files to disk and
replaying parse+chunk against them (the REINGEST healing-action follow-through)."""

import asyncio
import os

import pytest

import retrieval.store as store_module
from ingestion.chunker import chunk_document
from ingestion.parser import compute_hash, parse_file
from ingestion.reingest import (
    persisted_path,
    refresh_all_from_disk,
    reprocess_file,
    save_uploaded_file,
)
from retrieval.store import MultiDocStore

SAMPLE = b"Alpha bravo charlie delta echo foxtrot golf hotel india juliet."


@pytest.fixture(autouse=True)
def _no_background_embeddings(monkeypatch):
    # Keep these tests hermetic/fast — don't spin up the real embedding
    # thread (which would try to load sentence-transformers) on every
    # store.add_file() call.
    monkeypatch.setattr(store_module.MultiDocStore, "_trigger_embedding_precompute", lambda self, chunks: None)


def test_save_uploaded_file_writes_bytes_to_deterministic_path(tmp_path):
    path = save_uploaded_file(SAMPLE, "file123", "txt", str(tmp_path))
    assert path == persisted_path(str(tmp_path), "file123", "txt")
    assert os.path.exists(path)
    with open(path, "rb") as f:
        assert f.read() == SAMPLE


def test_reprocess_file_reparses_and_rechunks(tmp_path):
    path = save_uploaded_file(SAMPLE, "f1", "txt", str(tmp_path))
    chunks = reprocess_file(path, "f1", "doc.txt", "txt")
    assert len(chunks) >= 1
    assert chunks[0]["metadata"]["file_id"] == "f1"
    assert chunks[0]["metadata"]["filename"] == "doc.txt"


def _refresh(store, tmp_path, **kwargs):
    return asyncio.run(refresh_all_from_disk(store, str(tmp_path), **kwargs))


def _seed_store(file_id: str, filename: str, content: bytes) -> MultiDocStore:
    store = MultiDocStore()
    pages = parse_file(content, filename)
    chunks = chunk_document(pages=pages, file_id=file_id, filename=filename, file_type="txt")
    store.add_file(
        file_id=file_id, filename=filename,
        content_hash=compute_hash(content), chunks=chunks, file_type="txt",
    )
    return store


def test_refresh_all_from_disk_replaces_chunks_for_persisted_files(tmp_path):
    file_id = "f1"
    save_uploaded_file(SAMPLE, file_id, "txt", str(tmp_path))
    store = _seed_store(file_id, "doc.txt", SAMPLE)

    summary = _refresh(store, tmp_path)

    assert summary == {"refreshed": ["doc.txt"], "skipped": []}
    assert file_id in store.files
    assert store.total_chunks() >= 1


def test_refresh_all_from_disk_skips_files_with_no_persisted_copy(tmp_path):
    store = _seed_store("f2", "doc.txt", SAMPLE)  # never persisted to tmp_path

    summary = _refresh(store, tmp_path)

    assert summary == {"refreshed": [], "skipped": ["doc.txt"]}
    # Original file/chunks are untouched, not deleted, on a skip.
    assert "f2" in store.files
    assert store.total_chunks() >= 1


def test_refresh_all_from_disk_handles_mixed_persisted_and_missing_files(tmp_path):
    save_uploaded_file(SAMPLE, "f1", "txt", str(tmp_path))
    store = _seed_store("f1", "persisted.txt", SAMPLE)

    other_content = b"Kilo lima mike november oscar papa quebec romeo sierra."
    pages = parse_file(other_content, "missing.txt")
    chunks = chunk_document(pages=pages, file_id="f3", filename="missing.txt", file_type="txt")
    store.add_file(
        file_id="f3", filename="missing.txt",
        content_hash=compute_hash(other_content), chunks=chunks, file_type="txt",
    )

    summary = _refresh(store, tmp_path)

    assert summary["refreshed"] == ["persisted.txt"]
    assert summary["skipped"] == ["missing.txt"]


@pytest.mark.parametrize("before, after", [("done", "waiting"), ("failed", "waiting"), (None, None)])
def test_refresh_sends_a_file_docling_had_read_back_to_docling(tmp_path, before, after):
    save_uploaded_file(SAMPLE, "f1", "txt", str(tmp_path))
    store = _seed_store("f1", "doc.txt", SAMPLE)
    store.files["f1"]["reread"] = before
    _refresh(store, tmp_path)
    assert store.files["f1"]["reread"] == after


# ── Nothing is lost ───────────────────────────────────────────────────────────

def _state(store):
    return dict(store.files["f1"]), [c["text"] for c in store.chunks], dict(store.file_hash_map)


@pytest.mark.parametrize("on_disk, ocr", [
    (b"7", True),           # a scan whose only real text is a page number
    (b"  \n ", False),      # nothing readable any more
])
def test_refresh_never_swaps_readable_text_for_less(tmp_path, on_disk, ocr):
    save_uploaded_file(on_disk, "f1", "txt", str(tmp_path))
    store = _seed_store("f1", "doc.txt", SAMPLE)
    store.files["f1"]["ocr"] = ocr
    before = _state(store)
    assert _refresh(store, tmp_path) == {"refreshed": [], "skipped": ["doc.txt"]}
    assert _state(store) == before


def test_refresh_keeps_a_file_when_the_library_is_full(tmp_path, monkeypatch):
    save_uploaded_file(SAMPLE, "f1", "txt", str(tmp_path))
    store = _seed_store("f1", "doc.txt", SAMPLE)
    before = _state(store)
    monkeypatch.setattr(store_module, "MAX_TOTAL_CHUNKS", 0)
    assert _refresh(store, tmp_path)["skipped"] == ["doc.txt"]
    assert _state(store) == before


def test_refresh_reads_the_saved_copy_and_keeps_the_upload_date(tmp_path):
    save_uploaded_file(b"Kilo lima mike november oscar papa quebec romeo.", "f1", "txt", str(tmp_path))
    store = _seed_store("f1", "doc.txt", SAMPLE)
    store.files["f1"]["uploaded_at"] = "2026-01-02T03:04:05+00:00"
    assert _refresh(store, tmp_path)["refreshed"] == ["doc.txt"]
    assert "Kilo" in store.chunks[0]["text"] and "Alpha" not in store.chunks[0]["text"]
    assert store.files["f1"]["uploaded_at"] == "2026-01-02T03:04:05+00:00"
    assert store.files["f1"]["chunk_count"] == len(store.chunks)


def test_a_file_removed_while_it_is_read_again_stays_removed(tmp_path):
    save_uploaded_file(SAMPLE, "f1", "txt", str(tmp_path))
    store = _seed_store("f1", "doc.txt", SAMPLE)
    saved = []

    async def save(file_id):
        saved.append(file_id)

    summary = _refresh(store, tmp_path, embed=lambda chunks: store.delete_file("f1"), save=save)
    assert summary == {"refreshed": [], "skipped": []}
    assert store.is_empty() and saved == []


def test_a_failed_save_is_reported(tmp_path):
    save_uploaded_file(SAMPLE, "f1", "txt", str(tmp_path))

    async def save(file_id):
        raise RuntimeError("database gone")

    summary = _refresh(_seed_store("f1", "doc.txt", SAMPLE), tmp_path, save=save)
    assert summary["sync_errors"] == [{"file": "doc.txt", "error": "database gone"}]
