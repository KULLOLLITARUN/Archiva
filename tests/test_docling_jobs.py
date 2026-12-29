"""Tests for ingestion/docling_jobs.py: a PDF stays searchable while it is read
again, and its passages are replaced only when that worked. Docling and Postgres
are faked; the tests that start a real program use a tiny one instead of Docling."""

import asyncio
import os
import shutil
import sys
import time

import pytest

import retrieval.store as store_module
from ingestion import docling_jobs
from ingestion.chunker import chunk_document
from ingestion.reingest import save_uploaded_file
from retrieval.store import MultiDocStore

QUICK = "Quarter Costs Q1 80,000 Q2 85,000 The budget was approved in March."
BETTER = [{"page": 1, "kind": "text", "text": "The budget was approved in March."},
          {"page": 1, "kind": "table", "title": "Budget", "columns": "Quarter | Costs", "text": "Q1 | 80,000\nQ2 | 85,000"}]
PAGE = "The budget was approved in March.\n\nBudget\nQuarter | Costs\nQ1 | 80,000\nQ2 | 85,000"


@pytest.fixture(autouse=True)
def calls(monkeypatch, tmp_path):
    monkeypatch.setattr(store_module.MultiDocStore, "_trigger_embedding_precompute", lambda self, chunks: None)
    monkeypatch.setattr(docling_jobs, "UPLOADED_DOCS_DIR", str(tmp_path))
    monkeypatch.setattr(docling_jobs, "ready", lambda: True)
    monkeypatch.setattr(docling_jobs, "precompute_embeddings", lambda chunks: None)
    monkeypatch.setattr(docling_jobs, "parse_file", lambda content, filename: [{"page": 1, "text": QUICK}])
    docling_jobs.allow_starting()

    calls = {"synced": [], "claims": [], "states": [], "deleted": [], "claim_ok": True, "touch_ok": True}
    monkeypatch.setattr(docling_jobs, "sync_file_to_postgres", lambda store, fid: calls["synced"].append(fid))
    monkeypatch.setattr(docling_jobs, "delete_file_from_postgres", calls["deleted"].append)
    monkeypatch.setattr(docling_jobs, "set_reread_state", lambda fid, state: calls["states"].append((fid, state)))
    monkeypatch.setattr(docling_jobs.pg, "db_claim_reread_job",
                        lambda fid, worker, lease: calls["claims"].append(fid) or calls["claim_ok"])
    monkeypatch.setattr(docling_jobs.pg, "db_touch_reread_job", lambda fid, worker: calls["touch_ok"])
    yield calls
    docling_jobs.stop()


def _store(tmp_path, *file_ids, reread="waiting"):
    store = MultiDocStore()
    for n, file_id in enumerate(file_ids or ["f1"]):
        store.add_file(
            file_id=file_id, filename=f"{file_id}.pdf", content_hash=f"hash-{file_id}", file_type="pdf",
            chunks=[{"chunk_id": f"{file_id}_old", "text": QUICK, "metadata": {"file_id": file_id, "page": 1}}],
            uploaded_at=f"2026-12-28T10:0{n}:00+00:00", reread=reread,
        )
        save_uploaded_file(b"%PDF", file_id, "pdf", str(tmp_path))
    return store


def _docling_gives(monkeypatch, entries=BETTER, error=None):
    def read(path, max_pages, on_progress):
        on_progress(1, 2)
        if error:
            raise error
        on_progress(2, 2)
        return entries
    monkeypatch.setattr(docling_jobs, "read_with_docling", read)


def _run_all(store):
    async def go():
        docling_jobs.start_next(store)
        while docling_jobs._tasks:
            await asyncio.gather(*docling_jobs._tasks)
    asyncio.run(go())


def _texts(store, file_id="f1"):
    return [c["text"] for c in store.get_file_chunks(file_id)]


# ── it worked ─────────────────────────────────────────────────────────────────

def test_the_better_reading_replaces_the_passages(monkeypatch, tmp_path, calls):
    _docling_gives(monkeypatch)
    store = _store(tmp_path)
    _run_all(store)

    assert _texts(store) == [" ".join(PAGE.split())]
    record = store.files["f1"]
    assert (record["reread"], record["chunk_count"], record["uploaded_at"]) == ("done", 1, "2026-12-28T10:00:00+00:00")
    assert calls["synced"] == ["f1"]


def test_the_quick_reading_stays_searchable_while_docling_works(monkeypatch, tmp_path):
    store = _store(tmp_path)
    seen = []

    def read(path, max_pages, on_progress):
        on_progress(1, 2)
        seen.append((_texts(store), docling_jobs.public_state(store.files["f1"])))
        return BETTER

    monkeypatch.setattr(docling_jobs, "read_with_docling", read)
    _run_all(store)
    assert seen == [([QUICK], {"state": "reading", "progress": (1, 2)})]


def test_files_are_read_one_at_a_time_oldest_first(monkeypatch, tmp_path):
    store = _store(tmp_path, "a", "b", "c")
    order = []
    monkeypatch.setattr(docling_jobs, "read_with_docling",
                        lambda path, max_pages, on_progress: order.append(os.path.basename(path)) or BETTER)
    _run_all(store)
    assert order == ["a.pdf", "b.pdf", "c.pdf"]
    assert {r["reread"] for r in store.files.values()} == {"done"}


def test_only_files_that_were_marked_are_read(monkeypatch, tmp_path, calls):
    _docling_gives(monkeypatch)
    for state in (None, "done", "failed"):
        store = _store(tmp_path, reread=state)
        _run_all(store)
        assert _texts(store) == [QUICK]
    assert calls["claims"] == []


# ── it didn't ─────────────────────────────────────────────────────────────────

def test_a_failure_keeps_the_quick_reading_and_is_not_tried_again(monkeypatch, tmp_path, calls):
    _docling_gives(monkeypatch, error=RuntimeError("out of memory"))
    store = _store(tmp_path)
    _run_all(store)
    _run_all(store)

    assert _texts(store) == [QUICK]
    assert store.files["f1"]["reread"] == "failed"
    assert calls["states"] == [("f1", "failed")] and calls["claims"] == ["f1"] and calls["synced"] == []


def test_a_missing_upload_keeps_the_quick_reading(monkeypatch, tmp_path):
    _docling_gives(monkeypatch)
    store = _store(tmp_path)
    os.remove(tmp_path / "f1.pdf")
    _run_all(store)
    assert _texts(store) == [QUICK] and store.files["f1"]["reread"] == "failed"


def test_a_full_library_keeps_the_quick_reading(monkeypatch, tmp_path):
    _docling_gives(monkeypatch, [BETTER[0], {**BETTER[0], "page": 2, "text": "Page two."}])
    monkeypatch.setattr(store_module, "MAX_TOTAL_CHUNKS", 1)
    store = _store(tmp_path)
    _run_all(store)
    assert _texts(store) == [QUICK] and store.files["f1"]["reread"] == "failed"


def test_a_file_owned_by_another_worker_is_left_alone(monkeypatch, tmp_path, calls):
    _docling_gives(monkeypatch)
    calls["claim_ok"] = False
    store = _store(tmp_path)
    _run_all(store)
    assert _texts(store) == [QUICK] and store.files["f1"]["reread"] == "waiting"


def test_losing_the_lease_stops_the_job_without_a_failure(monkeypatch, tmp_path, calls):
    _docling_gives(monkeypatch)
    store = _store(tmp_path)

    def touch(fid, worker):
        calls["claim_ok"] = False      # somebody else has it now
        return False

    monkeypatch.setattr(docling_jobs.pg, "db_touch_reread_job", touch)
    _run_all(store)
    assert _texts(store) == [QUICK] and store.files["f1"]["reread"] == "waiting" and calls["states"] == []


def test_removing_the_file_stops_the_job(monkeypatch, tmp_path, calls):
    store = _store(tmp_path)

    def read(path, max_pages, on_progress):
        store.delete_file("f1")
        on_progress(1, 2)
        raise AssertionError("should have been stopped")

    monkeypatch.setattr(docling_jobs, "read_with_docling", read)
    _run_all(store)
    assert "f1" not in store.files and calls["synced"] == [] and calls["states"] == []


def test_a_file_removed_while_it_is_saved_does_not_come_back(monkeypatch, tmp_path, calls):
    _docling_gives(monkeypatch)
    store = _store(tmp_path)
    monkeypatch.setattr(docling_jobs, "sync_file_to_postgres", lambda s, fid: s.delete_file(fid))
    _run_all(store)
    assert calls["deleted"] == ["f1"]


def test_a_long_file_keeps_its_last_page(monkeypatch, tmp_path):
    """The quick reading stopped at the limit on page 3. Docling's needs more passages for those pages."""
    monkeypatch.setattr(docling_jobs, "MAX_CHUNKS_PER_FILE", 3)
    monkeypatch.setattr(docling_jobs, "parse_file", lambda content, filename: [
        {"page": n, "text": f"page {n}"} for n in range(1, 10)])
    asked = []

    def read(path, max_pages, on_progress):
        asked.append(max_pages)
        return [{"page": n, "kind": kind, "text": f"page {n} {kind}"} for n in (1, 2) for kind in ("text", "table")]

    monkeypatch.setattr(docling_jobs, "read_with_docling", read)
    store = _store(tmp_path)
    store.delete_file("f1")
    store.add_file("f1", "f1.pdf", "h", [
        {"chunk_id": f"o{n}", "text": f"page {n}", "metadata": {"file_id": "f1", "page": n}} for n in (1, 2, 3)],
        "pdf", reread="waiting")
    _run_all(store)
    assert asked == [3]
    assert _texts(store) == ["page 1 text page 1 table", "page 2 text page 2 table", "page 3"]


def test_far_too_many_passages_keep_the_quick_reading(monkeypatch, tmp_path):
    monkeypatch.setattr(docling_jobs, "MAX_CHUNKS_PER_FILE", 1)
    _docling_gives(monkeypatch, [{**BETTER[0], "page": n, "text": f"page {n}"} for n in (1, 2, 3)])
    monkeypatch.setattr(docling_jobs, "parse_file", lambda content, filename: [{"page": 1, "text": QUICK}])
    store = _store(tmp_path)
    _run_all(store)
    assert _texts(store) == [QUICK] and store.files["f1"]["reread"] == "failed"


# ── nothing may be lost ───────────────────────────────────────────────────────

def test_a_page_docling_did_not_read_keeps_the_quick_reading():
    quick = [{"page": 1, "text": "alpha"}, {"page": 2, "text": "beta"}, {"page": 2, "text": "Col=1, B=2"}]
    better = [{"page": 1, "kind": "text", "text": "alpha"}]
    assert docling_jobs.combine(quick, better) == [better[0], quick[1], quick[2]]


def test_a_page_where_docling_missed_text_keeps_both():
    quick = [{"page": 1, "text": "Invoice 4471 Total due 912 Pay by 14 May to the account below"}]
    better = [{"page": 1, "kind": "text", "text": "Invoice 4471"}]
    assert docling_jobs.combine(quick, better) == [*better, *quick]


def test_a_table_only_the_quick_reading_found_is_kept():
    # Real Docling took the table of tests/fixtures/quarterly_budget.pdf for
    # ordinary text: every word was there, but the rows were gone.
    text = {"page": 1, "text": "Budget Quarter Costs Q1 80000"}
    table = {"page": 1, "text": "Quarter=Q1, Costs=80000"}
    as_text = {"page": 1, "kind": "text", "text": "Budget Quarter Costs Q1 80000"}
    assert docling_jobs.combine([text, table], [as_text]) == [as_text, table]

    found = {"page": 1, "kind": "table", "text": "Quarter=Q1, Costs=80000"}
    assert docling_jobs.combine([text, table], [as_text, found]) == [
        {**as_text, "text": "Budget Quarter Costs Q1 80000\n\nQuarter=Q1, Costs=80000"}]


def test_a_caption_that_is_only_in_the_table_title_is_not_missing():
    quick = [{"page": 1, "text": "Table 5. Travel limits for the current year City Delhi"}]
    better = [{"page": 1, "kind": "table", "title": "Table 5. Travel limits for the current year", "text": "City=Delhi"}]
    assert docling_jobs.combine(quick, better) == [docling_jobs.whole_page(better)]


def test_words_joined_or_split_differently_do_not_count_as_missing():
    quick = [{"page": 1, "text": "The reim-\nbursement li mit is $12,200 for every em ployee"}]
    better = [{"page": 1, "kind": "text", "text": "The reimbursement limit is $12,200 for every employee"}]
    assert docling_jobs.combine(quick, better) == better


def test_a_page_is_kept_together_with_its_tables_in_their_place():
    after = {"page": 1, "kind": "text", "text": "Figures in dollars."}
    assert docling_jobs.whole_page([*BETTER, after]) == {"page": 1, "kind": "text", "text": f"{PAGE}\n\nFigures in dollars."}


def test_every_part_of_a_long_table_says_what_it_is():
    rows = [f"{n},000 | {n + 1},000 | {n * 7} | {n * 9}" for n in range(400)]
    page = docling_jobs.whole_page([{"page": 1, "kind": "table", "title": "Amounts for 2025",
                                     "columns": "Over | Not over | 1st | 2nd", "text": "\n".join(rows)}])
    parents = {c["metadata"]["parent_text"] for c in chunk_document([page], "f", "a.pdf", "pdf")}
    assert len(parents) > 1
    assert all(p.startswith("Amounts for 2025\nOver | Not over | 1st | 2nd\n") for p in parents)
    kept = "\n".join(parents).split("\n")
    assert all(kept.count(row) == 1 for row in rows)


def test_pages_stay_in_order():
    quick = [{"page": n, "text": f"page {n} words"} for n in (1, 2, 3)]
    better = [{"page": n, "kind": "text", "text": f"page {n} words"} for n in (1, 3)]
    assert [e["page"] for e in docling_jobs.combine(quick, better)] == [1, 2, 3]


# ── what the page is told ─────────────────────────────────────────────────────

@pytest.mark.parametrize("reread, shown", [
    (None, None), ("waiting", {"state": "waiting", "progress": None}),
    ("done", {"state": "done", "progress": None}), ("failed", {"state": "failed", "progress": None}),
])
def test_public_state(reread, shown):
    assert docling_jobs.public_state({"file_id": "x", "reread": reread}) == shown


def test_nothing_is_promised_when_docling_is_switched_off(monkeypatch):
    monkeypatch.setattr(docling_jobs, "ready", lambda: False)
    assert docling_jobs.public_state({"file_id": "x", "reread": "waiting"}) is None
    assert docling_jobs.public_state({"file_id": "x", "reread": "done"})["state"] == "done"


def test_docling_is_off_without_a_folder_or_with_an_empty_one(monkeypatch, tmp_path):
    monkeypatch.undo()
    for folder in ("", str(tmp_path)):
        monkeypatch.setattr(docling_jobs, "DOCLING_DIR", folder)
        assert docling_jobs.ready() is False


# ── the separate program ──────────────────────────────────────────────────────

def _program(monkeypatch, tmp_path, code):
    script = tmp_path / "reader.py"
    script.write_text(code, encoding="utf-8")
    monkeypatch.setattr(docling_jobs, "reader_command",
                        lambda folder, *args: [sys.executable, "-I", "-X", "utf8", str(script), *args])


def test_program_reports_progress_and_returns_its_entries(monkeypatch, tmp_path):
    _program(monkeypatch, tmp_path, """
import json, sys
print("a line that is not progress")
print(json.dumps({"done": 1, "total": 3}), flush=True)
json.dump({"entries": [{"page": 1, "kind": "text", "text": sys.argv[1]}]}, open(sys.argv[2], "w"))
""")
    seen = []
    entries = docling_jobs.read_with_docling("in.pdf", 9, lambda *p: seen.append(p))
    assert seen == [(1, 3)] and entries[0]["text"] == "in.pdf"


def test_program_error_is_reported_by_its_last_line(monkeypatch, tmp_path):
    _program(monkeypatch, tmp_path, "raise ValueError('not a PDF')")
    with pytest.raises(RuntimeError, match="ValueError: not a PDF"):
        docling_jobs.read_with_docling("in.pdf", 9, lambda *p: None)


def test_program_is_stopped_when_the_job_is_cancelled(monkeypatch, tmp_path):
    _program(monkeypatch, tmp_path, "import time\nprint('{\"done\": 1, \"total\": 9}', flush=True)\ntime.sleep(60)")

    def cancel(done, total):
        raise docling_jobs.Cancelled()

    started = time.monotonic()
    with pytest.raises(docling_jobs.Cancelled):
        docling_jobs.read_with_docling("in.pdf", 9, cancel)
    assert time.monotonic() - started < 20 and docling_jobs._process is None


def test_a_log_file_still_in_use_does_not_turn_a_stop_into_a_failure(monkeypatch, tmp_path):
    # Windows: a program just ended can hold its files a moment longer, and the
    # folder can't be deleted. A stopped job marked 'failed' is never read again.
    _program(monkeypatch, tmp_path, "import time\nprint('{\"done\": 1, \"total\": 9}', flush=True)\ntime.sleep(60)")
    command, held = docling_jobs.reader_command, []

    def remember_folder(folder, *args):
        held.append(os.path.join(os.path.dirname(args[1]), "log.txt"))
        return command(folder, *args)

    def cancel(done, total):
        held.append(open(held[0], "rb"))
        raise docling_jobs.Cancelled()

    monkeypatch.setattr(docling_jobs, "reader_command", remember_folder)
    try:
        with pytest.raises(docling_jobs.Cancelled):
            docling_jobs.read_with_docling("in.pdf", 9, cancel)
    finally:
        held[1].close()
        shutil.rmtree(os.path.dirname(held[0]), ignore_errors=True)


def test_program_that_hangs_is_stopped(monkeypatch, tmp_path):
    monkeypatch.setattr(docling_jobs, "DOCLING_STALL_SECONDS", 1)
    _program(monkeypatch, tmp_path, "import time; time.sleep(60)")
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="no progress"):
        docling_jobs.read_with_docling("in.pdf", 9, lambda *p: None)
    assert time.monotonic() - started < 20


def test_program_is_stopped_if_the_app_closed_just_before_it_started(monkeypatch, tmp_path):
    _program(monkeypatch, tmp_path, "import time; time.sleep(60)")
    docling_jobs.stop()
    started = time.monotonic()
    with pytest.raises(docling_jobs.Cancelled):
        docling_jobs.read_with_docling("in.pdf", 9, lambda *p: None)
    assert time.monotonic() - started < 20


def test_program_does_not_get_the_apps_secrets(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "secret")
    monkeypatch.setenv("GROQ_API_KEYS", "secret")
    monkeypatch.setenv("DATABASE_URL", "secret")
    env = docling_jobs.reader_environment("D:/docling")
    assert "secret" not in env.values()
    assert env["HF_HUB_OFFLINE"] == "1"      # a document being read causes no network traffic
    assert "HF_HUB_OFFLINE" not in docling_jobs.reader_environment("D:/docling", online=True)
