"""
HTTP-level tests for reading a PDF again with Docling (main.py's /upload ->
ingestion/docling_jobs.py), against a disposable Postgres. Docling is faked.
Same isolation convention as tests/test_api_ocr.py.
"""

import threading
import time
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from db import postgres as pg


def _postgres_available() -> bool:
    try:
        with pg.get_db():
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _postgres_available(), reason="Postgres not reachable at DATABASE_URL"
)

from fastapi.testclient import TestClient

import main
import retrieval.store as store_module
from ingestion import docling_jobs, ocr_jobs

PDF = (Path(__file__).parent / "fixtures" / "quarterly_budget.pdf").read_bytes()
BETTER = [{"page": 1, "kind": "table", "text": "Budget\nQuarter=Q1, Costs=$80,000"}]


class FakeDocling:
    """Reads when released, so a test can look at the app while it is 'working'."""

    def __init__(self):
        self.release, self.reads, self.error = threading.Event(), 0, None

    def read(self, path, max_pages, on_progress):
        self.reads += 1
        on_progress(1, 4)
        while not self.release.wait(0.05):
            on_progress(1, 4)
        if self.error:
            raise self.error
        return BETTER


@pytest.fixture()
def docling(monkeypatch, tmp_path):
    fake = FakeDocling()
    monkeypatch.setattr(store_module.MultiDocStore, "_trigger_embedding_precompute", lambda self, chunks: None)
    monkeypatch.setattr(main, "precompute_embeddings", lambda chunks: None)
    for module in (main, ocr_jobs, docling_jobs):
        monkeypatch.setattr(module, "UPLOADED_DOCS_DIR", str(tmp_path))
    monkeypatch.setattr(docling_jobs, "ready", lambda: True)
    monkeypatch.setattr(docling_jobs, "read_with_docling", fake.read)
    monkeypatch.setattr(docling_jobs, "precompute_embeddings", lambda chunks: None)
    # The fake's one table leaves out most of the page on purpose.
    monkeypatch.setattr(docling_jobs, "MIN_KEPT_SHARE", 0)
    main.limiter.reset()
    pg.init_db()
    with pg.get_db() as db:
        db.execute("TRUNCATE chunks, documents, feedback_logs, chat_sessions")
    yield fake
    fake.release.set()
    with pg.get_db() as db:
        db.execute("TRUNCATE chunks, documents, feedback_logs, chat_sessions")


@pytest.fixture()
def client(docling):
    with TestClient(main.app) as c:
        yield c


def _upload(client, name="budget.pdf", content=PDF):
    return client.post("/upload", files={"file": (name, content, "application/pdf")}).json()


def _file(client):
    files = client.get("/docs-loaded").json()["files"]
    return files[0] if files else None


def _wait(condition, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def _state(client):
    return _file(client)["reread"]["state"]


def test_pdf_is_ready_at_once_and_better_later(client, docling):
    uploaded = _upload(client)
    assert uploaded["status"] == "ok" and uploaded["chunk_count"] > 0

    _wait(lambda: _file(client)["reread"] == {"state": "reading", "progress": [1, 4]})
    during = _file(client)
    assert during["status"] == "ready" and during["chunk_count"] == uploaded["chunk_count"]

    docling.release.set()
    _wait(lambda: pg.db_get_document(uploaded["file_id"])["reread"] == "done")
    after = _file(client)
    assert after["reread"] == {"state": "done", "progress": None}
    assert after["uploaded_at"] == during["uploaded_at"]
    saved = pg.db_get_chunks_for_file(uploaded["file_id"])
    assert [c["text"] for c in saved] == [" ".join(BETTER[0]["text"].split())]
    assert saved[0]["metadata"]["section"] == "Page 1"      # the table stays with its page
    assert pg.db_get_document(uploaded["file_id"])["chunk_count"] == after["chunk_count"] == 1


def test_failure_leaves_the_upload_as_it_was(client, docling):
    docling.error = RuntimeError("out of memory")
    docling.release.set()
    uploaded = _upload(client)
    _wait(lambda: _state(client) == "failed")
    row = pg.db_get_document(uploaded["file_id"])
    assert (row["status"], row["reread"], row["ocr_worker"]) == ("ready", "failed", None)
    assert len(pg.db_get_chunks_for_file(uploaded["file_id"])) == uploaded["chunk_count"]


def test_only_pdfs_are_read_again_and_only_with_docling(client, docling, monkeypatch):
    assert _upload(client, "notes.txt", b"The review is held in March.")["status"] == "ok"
    assert _file(client)["reread"] is None
    monkeypatch.setattr(docling_jobs, "ready", lambda: False)
    uploaded = _upload(client)
    assert uploaded["status"] == "ok"
    assert pg.db_get_document(uploaded["file_id"])["reread"] is None
    assert docling.reads == 0


def test_removing_the_file_stops_the_reading_for_good(client, docling):
    uploaded = _upload(client)
    _wait(lambda: _state(client) == "reading")
    assert client.delete(f"/files/{uploaded['file_id']}").json()["deleted"] is True
    _wait(lambda: docling_jobs._running is None)
    docling.release.set()
    assert _file(client) is None and pg.db_get_document(uploaded["file_id"]) is None


def test_a_restart_reads_the_file_again(docling):
    with TestClient(main.app) as first:
        uploaded = _upload(first)
        _wait(lambda: _state(first) == "reading")
        # The first run dies here: its lease goes stale and it never finishes.
        with pg.get_db() as db:
            db.execute("UPDATE documents SET ocr_worker = 'dead', ocr_heartbeat = now() - interval '1 day'")
        _wait(lambda: docling_jobs._running is None or docling.reads > 1)
    docling.release.set()
    with TestClient(main.app) as second:
        _wait(lambda: pg.db_get_document(uploaded["file_id"])["reread"] == "done")
        assert _file(second)["chunk_count"] == 1


# ── the lease ─────────────────────────────────────────────────────────────────

def _waiting(doc_id="d1", reread="waiting"):
    pg.db_replace_document(doc_id, "a.pdf", "pdf", f"h-{doc_id}", [], reread=reread)


def test_one_owner_until_the_lease_lapses(docling):
    _waiting()
    assert pg.db_claim_reread_job("d1", "worker-a", 60) is True
    assert pg.db_claim_reread_job("d1", "worker-b", 60) is False
    assert pg.db_touch_reread_job("d1", "worker-a") is True
    assert pg.db_touch_reread_job("d1", "worker-b") is False
    assert pg.db_claim_reread_job("d1", "worker-b", -1) is True      # a's lease is over
    assert pg.db_touch_reread_job("d1", "worker-a") is False


def test_only_a_waiting_document_can_be_claimed(docling):
    for state in (None, "done", "failed"):
        _waiting(reread=state)
        assert pg.db_claim_reread_job("d1", "worker-a", 60) is False


def test_deleting_or_finishing_ends_the_lease(docling):
    _waiting()
    pg.db_claim_reread_job("d1", "worker-a", 60)
    pg.db_set_reread_state("d1", "failed")
    assert pg.db_touch_reread_job("d1", "worker-a") is False
    _waiting("d2")
    pg.db_claim_reread_job("d2", "worker-a", 60)
    pg.db_delete_document("d2")
    assert pg.db_touch_reread_job("d2", "worker-a") is False


def test_documents_from_before_are_not_picked_up(docling):
    """An existing library must stay as it is: the new column starts as NULL."""
    with pg.get_db() as db:
        db.execute("INSERT INTO documents (id, filename, file_type, content_hash) VALUES ('old', 'old.pdf', 'pdf', 'x')")
    docling.release.set()
    with TestClient(main.app) as c:
        assert _file(c)["reread"] is None
    assert docling.reads == 0
