"""
An upload must not stop the app for everybody else.

/upload read, chunked, embedded and saved the file on the event loop, so no
other request was answered until it was done: 44 s for a 200-page PDF. The slow
work now runs on worker threads, which makes new overlaps possible: the same
file twice at once, and "clear all" while a file is being saved.
"""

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
    main.limiter.reset()
    pg.init_db()
    _truncate_tables()
    with TestClient(main.app) as c:
        yield c
    _truncate_tables()


@pytest.mark.parametrize("name, content, says", [
    ("empty.txt", b"", "The file is empty."),
    ("blank.txt", b" \n\n ", "The file is empty."),
    ("photo.html", b"<html><body><img src='a.png'></body></html>", "Text inside pictures can't be read"),
])
def test_a_file_without_text_gets_a_reason_that_fits_it(client, name, content, says):
    # An empty .txt used to be told to convert its scanned PDF.
    body = client.post("/upload", files={"file": (name, content)}).json()
    assert body["status"] == "error"
    assert says in body["message"]
    assert "scanned" not in body["message"].lower()


@pytest.fixture()
def people():
    with ThreadPoolExecutor(4) as pool:
        yield pool


def _upload(client, name="a.txt", content=TEXT):
    return client.post("/upload", files={"file": (name, content, "text/plain")}).json()


def _hold(monkeypatch, name):
    gate = Gate(getattr(main, name))
    monkeypatch.setattr(main, name, gate)
    return gate


def _live_rows():
    return [d for d in pg.db_list_all_documents() if not d["is_deleted"]]


@pytest.mark.parametrize("step", [
    "compute_hash", "parse_file", "chunk_document", "precompute_embeddings",
    "save_uploaded_file", "sync_file_to_postgres",
])
def test_the_app_answers_during_every_slow_step(client, people, monkeypatch, step):
    gate = _hold(monkeypatch, step)
    upload = people.submit(_upload, client)
    try:
        assert gate.reached.wait(WAIT_S)
        health = people.submit(client.get, "/health").result(timeout=WAIT_S / 2)
        assert health.status_code == 200 and not upload.done()
    finally:
        gate.go.set()
    assert upload.result(WAIT_S)["status"] == "ok"
    assert len(_live_rows()) == 1


def test_the_same_file_twice_at_once_is_added_once(client, people, monkeypatch):
    gate = _hold(monkeypatch, "parse_file")
    uploads = [people.submit(_upload, client, name) for name in ("a.txt", "b.txt")]
    assert gate.reached.wait(WAIT_S)
    time.sleep(0.3)                       # both are past the first duplicate check
    gate.go.set()
    results = [u.result(WAIT_S) for u in uploads]
    assert sorted(r["status"] for r in results) == ["duplicate", "ok"]
    assert results[0]["file_id"] == results[1]["file_id"]
    assert client.get("/docs-loaded").json()["total_files"] == 1
    assert len(_live_rows()) == 1


def test_files_are_read_one_at_a_time(client, people, monkeypatch):
    running, most, real = [], [], main.parse_file

    def parse(content, filename):
        running.append(filename)
        most.append(len(running))
        time.sleep(0.1)
        running.remove(filename)
        return real(content, filename)

    monkeypatch.setattr(main, "parse_file", parse)
    uploads = [people.submit(_upload, client, f"{i}.txt", TEXT + str(i).encode()) for i in range(3)]
    assert [u.result(WAIT_S)["status"] for u in uploads] == ["ok"] * 3
    assert most == [1, 1, 1]


def test_a_file_is_embedded_before_searches_can_see_it(client, monkeypatch):
    # A search waits for missing embeddings, so adding first would stall questions.
    seen = []
    monkeypatch.setattr(main, "precompute_embeddings", lambda chunks: seen.append(main.store.is_empty()))
    assert _upload(client)["status"] == "ok"
    assert seen == [True]


def test_an_embedding_failure_does_not_fail_the_upload(client, monkeypatch):
    def fail(chunks):
        raise RuntimeError("model missing")
    monkeypatch.setattr(main, "precompute_embeddings", fail)
    assert _upload(client)["status"] == "ok"


def test_clear_all_during_the_save_does_not_bring_the_file_back(client, people, monkeypatch):
    read, go = threading.Event(), threading.Event()

    def late_save(store, file_id):
        # The worst case: the document is read just before it is cleared, and written after.
        record, chunks = store.files[file_id], store.get_file_chunks(file_id)
        read.set()
        assert go.wait(WAIT_S)
        pg.db_replace_document(file_id, record["filename"], record["file_type"], record["hash"], chunks)

    monkeypatch.setattr(main, "sync_file_to_postgres", late_save)
    upload = people.submit(_upload, client)
    assert read.wait(WAIT_S)
    assert client.delete("/documents/clear-all").status_code == 200
    go.set()

    result = upload.result(WAIT_S)
    assert result["status"] == "error" and "removed" in result["message"]
    assert _live_rows() == []
    assert client.get("/docs-loaded").json()["total_files"] == 0


def test_a_reload_cannot_drop_a_file_that_is_being_saved(client, people, monkeypatch):
    gate = _hold(monkeypatch, "sync_file_to_postgres")
    upload = people.submit(_upload, client)
    assert gate.reached.wait(WAIT_S)
    assert synchronizer._guard_depth == 1
    gate.go.set()
    assert upload.result(WAIT_S)["status"] == "ok"
    assert synchronizer._guard_depth == 0


def test_a_full_library_says_so_without_embedding(client, monkeypatch):
    embedded = []
    monkeypatch.setattr(store_module, "MAX_TOTAL_CHUNKS", 0)
    monkeypatch.setattr(main, "precompute_embeddings", embedded.append)
    assert _upload(client)["status"] == "limit"
    assert embedded == []


def test_a_file_that_cannot_be_read_gives_the_reason(client, monkeypatch):
    def broken(content, filename):
        raise ValueError("bad file")
    monkeypatch.setattr(main, "parse_file", broken)
    result = _upload(client)
    assert result["status"] == "error" and result["message"] == "Parse error: bad file"
