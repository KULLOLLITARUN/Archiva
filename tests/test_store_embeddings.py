"""Tests for MultiDocStore.wait_for_embeddings(). Every document is embedded on
its own background thread, so a wait has to cover all of them (or exactly the
one asked for), not just whichever was added last.

The embedder is faked: a test holds a document's embedding back and releases it
when it wants to, so nothing here depends on timing luck or loads a model."""

import pickle
import sys
import threading
import time

import pytest

from db import store_sync
from retrieval.store import MultiDocStore


class FakeEmbedder:
    """Stands in for retrieval/dense.py. Embeds at once unless told to hold a document."""

    def __init__(self):
        self._gates = {}

    def hold(self, *file_ids):
        self._gates.update({file_id: threading.Event() for file_id in file_ids})

    def release(self, *file_ids):
        for file_id in file_ids or list(self._gates):
            self._gates[file_id].set()

    def precompute_embeddings(self, chunks):
        gate = self._gates.get(chunks[0]["metadata"]["file_id"])
        if gate is not None:
            gate.wait(30)
        for chunk in chunks:
            chunk["_embedding"] = [1.0]


@pytest.fixture
def embedder(monkeypatch):
    fake = FakeEmbedder()
    monkeypatch.setitem(sys.modules, "retrieval.dense", fake)   # add_file()'s thread imports it from here
    running_before = set(threading.enumerate())
    yield fake
    # Finish every thread this test started before the real module comes back.
    fake.release()
    for thread in set(threading.enumerate()) - running_before:
        thread.join(10)


@pytest.fixture
def saved(monkeypatch):
    """What sync_file_to_postgres() wrote: file_id -> each chunk's embedding at that moment."""
    written = {}

    def replace_document(file_id, filename, file_type, content_hash, chunks, ocr=False, reread=None):
        written[file_id] = [chunk.get("_embedding") for chunk in chunks]

    monkeypatch.setattr(store_sync.pg, "db_replace_document", replace_document)
    monkeypatch.setattr(store_sync, "synchronizer", store_sync.StoreSynchronizer())
    return written


def _add(store, *file_ids):
    for file_id in file_ids:
        chunk = {
            "chunk_id": f"{file_id}_c0", "text": f"text of {file_id}",
            "metadata": {"file_id": file_id, "filename": f"{file_id}.txt", "content_hash": file_id},
        }
        assert store.add_file(file_id, f"{file_id}.txt", f"hash-{file_id}", [chunk], "txt") == (file_id, "ok")


def _embedded(store):
    return {c["metadata"]["file_id"] for c in store.chunks if "_embedding" in c}


def _start(function, *args):
    thread = threading.Thread(target=function, args=args, daemon=True)
    thread.start()
    return thread


def _still_waiting(thread):
    thread.join(0.2)
    return thread.is_alive()


def _finishes(thread):
    thread.join(10)   # far below the 120s default timeout, so giving up can't look like finishing
    return not thread.is_alive()


# ── Waiting for every document ──────────────────────────────────────────────────

def test_waits_for_every_document_not_just_the_last_one_added(embedder):
    store = MultiDocStore()
    embedder.hold("first", "second")
    _add(store, "first", "second", "last")

    waiting = _start(store.wait_for_embeddings)
    assert _still_waiting(waiting)
    embedder.release("second")
    assert _still_waiting(waiting)
    embedder.release("first")
    assert _finishes(waiting)
    assert _embedded(store) == {"first", "second", "last"}


def test_nothing_to_wait_for_is_a_silent_no_op(embedder, capsys):
    store = MultiDocStore()
    store.wait_for_embeddings()
    store.wait_for_embeddings("no-such-file")
    assert capsys.readouterr().out == ""   # it announces a wait only when there is one


def test_timeout_limits_the_whole_wait_not_each_document(embedder, capsys):
    store = MultiDocStore()
    files = [f"f{i}" for i in range(8)]
    embedder.hold(*files)
    _add(store, *files)

    started = time.monotonic()
    store.wait_for_embeddings(timeout=0.5)
    assert time.monotonic() - started < 2.5   # one timeout per document would take 4s
    assert "8 document(s)" in capsys.readouterr().out


def test_document_that_timed_out_is_waited_for_again_next_time(embedder):
    store = MultiDocStore()
    embedder.hold("slow")
    _add(store, "slow")
    store.wait_for_embeddings(timeout=0.05)
    assert _embedded(store) == set()

    waiting = _start(store.wait_for_embeddings)
    assert _still_waiting(waiting)
    embedder.release("slow")
    assert _finishes(waiting)
    assert _embedded(store) == {"slow"}


def test_deleted_document_is_no_longer_waited_for(embedder):
    store = MultiDocStore()
    embedder.hold("deleted")
    _add(store, "deleted", "kept")
    store.delete_file("deleted")
    assert _finishes(_start(store.wait_for_embeddings))


def test_replaced_document_waits_for_its_new_chunks(embedder):
    # Re-processing deletes a file and adds it again under the same file_id.
    store = MultiDocStore()
    _add(store, "doc")
    store.wait_for_embeddings()
    store.delete_file("doc")
    embedder.hold("doc")
    _add(store, "doc", "other")

    waiting = _start(store.wait_for_embeddings, "doc")
    assert _still_waiting(waiting)
    embedder.release("doc")
    assert _finishes(waiting)
    assert _embedded(store) == {"doc", "other"}


def test_store_reloaded_from_postgres_is_waited_for_after_adopt(embedder):
    # A document stored without embeddings is embedded again on reload, by a
    # thread that belongs to the freshly loaded store.
    local, fresh = MultiDocStore(), MultiDocStore()
    embedder.hold("reloaded")
    _add(fresh, "reloaded")
    local.adopt(fresh)

    waiting = _start(local.wait_for_embeddings)
    assert _still_waiting(waiting)
    embedder.release("reloaded")
    assert _finishes(waiting)
    assert _embedded(local) == {"reloaded"}


def test_store_can_be_pickled_while_a_document_is_embedding(embedder):
    store = MultiDocStore()
    embedder.hold("doc")
    _add(store, "doc")   # a running thread can't be pickled
    copy = pickle.loads(pickle.dumps(store))
    copy.wait_for_embeddings()
    assert list(copy.files) == ["doc"]


# ── Saving one document ─────────────────────────────────────────────────────────

def test_document_is_saved_with_its_embeddings_when_another_was_added_after_it(embedder, saved):
    # The re-ingestion queue adds every document first and saves them afterwards,
    # and an upload can arrive while a finished scan is being saved.
    store = MultiDocStore()
    embedder.hold("first")
    _add(store, "first", "second")

    saving = _start(store_sync.sync_file_to_postgres, store, "first")
    assert _still_waiting(saving)
    assert saved == {}
    embedder.release("first")
    assert _finishes(saving)
    assert saved == {"first": [[1.0]]}


def test_saving_a_document_does_not_wait_for_another_one(embedder, saved):
    # /upload saves on the event loop: waiting for a big scan that is still
    # embedding would freeze the server for everyone.
    store = MultiDocStore()
    embedder.hold("big-scan")
    _add(store, "big-scan", "upload")

    assert _finishes(_start(store_sync.sync_file_to_postgres, store, "upload"))
    assert saved == {"upload": [[1.0]]}
    assert _embedded(store) == {"upload"}
