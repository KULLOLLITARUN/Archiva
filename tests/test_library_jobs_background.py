"""
Re-indexing test_docs/, reading the stored files again and clearing the library
must not stop the app for everybody else.

They ran on the event loop like uploads once did: three small files held every
other request for 5.5 s, and clearing 24 files for 1.6 s. Off the loop, other
requests can now land in the middle of them, which is what the rest checks.
"""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

psycopg = pytest.importorskip("psycopg")

from db import postgres as pg


def _postgres_available() -> bool:
    try:
        pg.init_db()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _postgres_available(), reason="Postgres not reachable at DATABASE_URL"
)

from fastapi.testclient import TestClient

import main
import ingestion.reingest as reingest
import retrieval.store as store_module
from db.store_sync import synchronizer

TEXT = b"Alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo."
WAIT_S = 10


class Gate:
    """Stands in for a slow step: tells when it was reached, and waits to be let go."""

    def __init__(self, real):
        self.real, self.reached, self.go = real, threading.Event(), threading.Event()

    def __call__(self, *args, **kwargs):
        self.reached.set()
        assert self.go.wait(WAIT_S), "never let go"
        return self.real(*args, **kwargs)


def _truncate_tables():
    with pg.get_db() as db:
        db.execute("TRUNCATE chunks, documents, feedback_logs, chat_sessions")


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(store_module.MultiDocStore, "_trigger_embedding_precompute", lambda self, chunks: None)
    monkeypatch.setattr(main, "precompute_embeddings", lambda chunks: None)
    monkeypatch.setattr(main, "UPLOADED_DOCS_DIR", str(tmp_path))
    monkeypatch.setattr(main, "REINGESTION_QUEUE_PATH", str(tmp_path / "queue.jsonl"))
    monkeypatch.setattr(main, "_library_job", asyncio.Lock())   # a lock belongs to one event loop
    monkeypatch.chdir(tmp_path)                                 # /reload reads ./test_docs
    (tmp_path / "test_docs").mkdir()
    main.limiter.reset()
    pg.init_db()
    _truncate_tables()
    with TestClient(main.app) as c:
        yield c
    _truncate_tables()


@pytest.fixture()
def people():
    with ThreadPoolExecutor(4) as pool:
        yield pool


def _upload(client, name="a.txt", content=TEXT):
    return client.post("/upload", files={"file": (name, content, "text/plain")}).json()["file_id"]


def _hold(monkeypatch, name, module=main):
    gate = Gate(getattr(module, name))
    monkeypatch.setattr(module, name, gate)
    return gate


def _live_ids():
    return {d["id"] for d in pg.db_list_all_documents() if not d["is_deleted"]}


def _reload(client):
    return client.post("/reload")


def _read_again(client):
    return client.post("/admin/reingestion-queue/process")


def _clear(client):
    return client.delete("/documents/clear-all")


def _queue(tmp_path, lines=1):
    with open(tmp_path / "queue.jsonl", "a", encoding="utf-8") as f:
        f.write("{}\n" * lines)


@pytest.mark.parametrize("job, module, step", [
    (_reload, main, "compute_hash"), (_reload, main, "parse_file"), (_reload, main, "chunk_document"),
    (_reload, main, "precompute_embeddings"), (_reload, main, "sync_file_to_postgres"),
    (_read_again, reingest, "reprocess_file"), (_read_again, main, "precompute_embeddings"),
    (_read_again, main, "sync_file_to_postgres"),
    (_clear, main, "db_list_all_documents"), (_clear, main, "delete_files_from_postgres"),
])
def test_the_app_answers_during_every_slow_step(client, people, monkeypatch, tmp_path, job, module, step):
    _upload(client)
    (tmp_path / "test_docs" / "new.txt").write_bytes(TEXT + b" New.")
    _queue(tmp_path)
    gate = _hold(monkeypatch, step, module)
    running = people.submit(job, client)
    try:
        assert gate.reached.wait(WAIT_S)
        health = people.submit(client.get, "/health").result(timeout=WAIT_S / 2)
        assert health.status_code == 200 and not running.done()
    finally:
        gate.go.set()
    assert running.result(WAIT_S).status_code == 200
    assert _live_ids() == set(main.store.files)
    assert synchronizer._guard_depth == 0


def test_clearing_the_library_stops_a_reindex(client, people, monkeypatch, tmp_path):
    for i in range(3):
        (tmp_path / "test_docs" / f"{i}.txt").write_bytes(TEXT + str(i).encode())
    gate = _hold(monkeypatch, "parse_file")
    running = people.submit(_reload, client)
    assert gate.reached.wait(WAIT_S)
    assert _clear(client).status_code == 200
    gate.go.set()
    assert running.result(WAIT_S).json()["loaded"] == 0
    assert _live_ids() == set() and main.store.is_empty()


def test_clearing_while_a_file_is_saved_does_not_bring_it_back(client, people, monkeypatch, tmp_path):
    (tmp_path / "test_docs" / "new.txt").write_bytes(TEXT)
    gate = _hold(monkeypatch, "sync_file_to_postgres")
    running = people.submit(_reload, client)
    assert gate.reached.wait(WAIT_S)
    assert _clear(client).json()["count"] == 1
    gate.go.set()
    assert running.result(WAIT_S).json()["loaded"] == 0
    assert _live_ids() == set() and main.store.is_empty()


def test_a_file_uploaded_while_the_library_is_cleared_is_kept(client, people, monkeypatch):
    _upload(client)
    gate = _hold(monkeypatch, "delete_files_from_postgres")
    clearing = people.submit(_clear, client)
    assert gate.reached.wait(WAIT_S)
    new = _upload(client, "b.txt", TEXT + b" Later.")
    gate.go.set()
    assert clearing.result(WAIT_S).json()["count"] == 1
    assert _live_ids() == set(main.store.files) == {new}


def test_two_reindexes_at_once_add_each_file_once(client, people, monkeypatch, tmp_path):
    (tmp_path / "test_docs" / "new.txt").write_bytes(TEXT)
    gate = _hold(monkeypatch, "parse_file")
    both = [people.submit(_reload, client) for _ in range(2)]
    assert gate.reached.wait(WAIT_S)
    time.sleep(0.3)
    gate.go.set()
    assert sorted(b.result(WAIT_S).json()["loaded"] for b in both) == [0, 1]
    assert len(_live_ids()) == 1


def test_a_save_that_fails_is_reported_and_the_rest_goes_on(client, monkeypatch, tmp_path):
    for i in range(2):
        (tmp_path / "test_docs" / f"{i}.txt").write_bytes(TEXT + str(i).encode())
    real, calls = main.sync_file_to_postgres, []

    def first_fails(store, file_id):
        calls.append(file_id)
        if len(calls) == 1:
            raise RuntimeError("database gone")
        real(store, file_id)

    monkeypatch.setattr(main, "sync_file_to_postgres", first_fails)
    body = _reload(client).json()
    assert (body["loaded"], body["failed"]) == (1, 1)
    assert "database gone" in body["log"][0]["msg"]


def test_requests_queued_while_files_are_read_again_are_kept(client, people, monkeypatch, tmp_path):
    _upload(client)
    _queue(tmp_path, 2)
    gate = _hold(monkeypatch, "reprocess_file", reingest)
    running = people.submit(_read_again, client)
    assert gate.reached.wait(WAIT_S)
    _queue(tmp_path)
    gate.go.set()
    body = running.result(WAIT_S).json()
    assert body["processed_queue_entries"] == 2 and body["refreshed"] == ["a.txt"]
    assert (tmp_path / "queue.jsonl").read_text(encoding="utf-8").splitlines() == ["{}"]


def test_clearing_also_removes_documents_only_postgres_knows(client):
    _upload(client)
    pg.db_upsert_document("stray", "stray.txt", "txt", 0, content_hash="h-stray")
    assert _clear(client).json()["count"] == 2
    assert _live_ids() == set()
