"""
ingestion/docling_jobs.py - reads a PDF again with Docling, in the background.

The parser /upload uses takes a fraction of a second a page but often misses a
table or breaks its rows. Docling gets them right at about 5 seconds a page. So
a PDF is searchable at once from the quick reading, and its passages are
replaced when Docling is done:

    uploaded (documents.reread='waiting', searchable)
        -> Docling, as a separate program            (ingestion/docling_reader.py)
        -> pages it missed filled in from the quick reading, chunk, embed
        -> passages replaced in the store and in Postgres   ('done')
        -> or nothing replaced                              ('failed')

Design notes
  * A separate program, with the Python in DOCLING_DIR. Docling needs a newer
    httpx than the pinned groq client can work with, and its 2 GB or more of
    memory is given back the moment it ends.
  * Optional. Without DOCLING_DIR nothing here starts and the app works as
    before.
  * One file at a time, oldest first, at low priority: a question asked
    meanwhile should not have to wait for it.
  * Ownership, restarts and deletes work as in ingestion/ocr_jobs.py: a lease
    in Postgres renewed after every page, taken over if it lapses. A job is
    claimed only when it is about to start, so waiting files need no lease.
"""

import asyncio
import json
import os
import re
import subprocess
import tempfile
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from config import (
    DOCLING_DIR, DOCLING_MAX_PAGES, DOCLING_STALL_SECONDS, MAX_CHUNKS_PER_FILE, UPLOADED_DOCS_DIR,
)
from db import postgres as pg
from db.store_sync import (
    delete_file_from_postgres, set_reread_state, sync_file_to_postgres, synchronizer,
)
from ingestion.chunker import chunk_document
from ingestion.ocr_jobs import WORKER_ID
from ingestion.parser import parse_file
from ingestion.reingest import persisted_path

# A page whose Docling text has less than this share of the quick reading's
# characters keeps the quick text as well. Measured on a 62-page guide: 57 pages
# had 0.92 or more, missing only the printer's marks outside the page; the other
# five, mostly charts and forms, had 0.42 to 0.87 and did miss text.
MIN_KEPT_SHARE = 0.9

# Under the 1,600 characters from which chunker.split_into_paragraphs() divides a block.
TABLE_BLOCK_CHARS = 1500

_READER = Path(__file__).with_name("docling_reader.py")
_WORD_CHARS = re.compile(r"[^\W_]+")

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docling")
_tasks: Set["asyncio.Task"] = set()          # strong references; asyncio keeps only weak ones
_running: Optional[str] = None               # file_id being read by THIS process
_progress: Dict[str, Tuple[int, int]] = {}   # file_id -> (pages done, pages in all)
_process: Optional[subprocess.Popen] = None
_stopped = False


class Cancelled(Exception):
    """The document was removed, or the job is no longer ours."""


# ── The separate program ──────────────────────────────────────────────────────

def docling_python(folder: str) -> str:
    inside = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    return os.path.join(folder, "venv", *inside)


def ready() -> bool:
    return bool(DOCLING_DIR) and os.path.exists(docling_python(DOCLING_DIR))


def reader_command(folder: str, *args: str) -> List[str]:
    # -I keeps this folder off the import path: "parser.py" and "tokenizer.py"
    # here would be picked up by Docling's own packages.
    return [docling_python(folder), "-I", "-X", "utf8", str(_READER), *args]


def reader_environment(folder: str, online: bool = False) -> Dict[str, str]:
    """The program's environment: no keys or passwords, and no network unless *online*."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GROQ_", "DATABASE_", "HF_"))}
    env.update(HF_HOME=os.path.join(folder, "models"), HF_HUB_DISABLE_TELEMETRY="1",
               HF_HUB_DISABLE_SYMLINKS="1")      # Windows only allows them in developer mode
    if not online:
        env["HF_HUB_OFFLINE"] = "1"
    return env


def read_with_docling(path: str, max_pages: int, on_progress: Callable[[int, int], None]) -> List[Dict]:
    """
    Run Docling on *path* and return its entries (see docling_reader.py).
    An exception from *on_progress* stops the program and is passed on.
    """
    global _process
    quiet = subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    # Windows can keep the files of a program that was just ended in use for a
    # moment. A folder left in Temp is better than an error in place of the result.
    with tempfile.TemporaryDirectory(prefix="archiva-docling-", ignore_cleanup_errors=True) as folder:
        output, log_path = os.path.join(folder, "output.json"), os.path.join(folder, "log.txt")
        command = reader_command(DOCLING_DIR, path, output, "--max-pages", str(max_pages))
        stalled = threading.Event()

        def give_up() -> None:
            stalled.set()
            process.kill()

        with open(log_path, "wb") as log:
            process = _process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                env=reader_environment(DOCLING_DIR), creationflags=quiet)
        if _stopped:                 # stop() ran before there was a program to end
            process.kill()
        timer = threading.Timer(DOCLING_STALL_SECONDS, give_up)
        try:
            timer.start()
            for line in process.stdout:
                if not line.startswith(b'{"done"'):
                    continue
                timer.cancel()
                event = json.loads(line)
                on_progress(event["done"], event["total"])
                timer = threading.Timer(DOCLING_STALL_SECONDS, give_up)
                timer.start()
            code = process.wait()
        finally:
            timer.cancel()
            process.kill()       # does nothing if it has ended
            process.wait()
            process.stdout.close()
            _process = None
        if _stopped:
            raise Cancelled()
        if stalled.is_set():
            raise RuntimeError(f"no progress for {DOCLING_STALL_SECONDS:.0f} s")
        if code:
            log_lines = Path(log_path).read_text(encoding="utf-8", errors="replace").strip().splitlines()
            raise RuntimeError(log_lines[-1] if log_lines else f"ended with code {code}")
        with open(output, encoding="utf-8") as f:
            return json.load(f)["entries"]


# ── Putting the two readings together ─────────────────────────────────────────

def _characters(entries: List[Dict]) -> Counter:
    # Letters and digits only: PDF text breaks and joins words differently from
    # one reader to the next ("reim-\nbursement"), but not the letters in them.
    return Counter("".join(_WORD_CHARS.findall(" ".join(" ".join((e.get("title", ""), e.get("columns", ""), e["text"])) for e in entries))).lower())


def _table_blocks(table: Dict) -> List[str]:
    """
    A table as blocks of rows, each starting with the table's name and column
    names. The chunker never divides a block this size, so rows from the middle
    of a long table still say what they are.
    """
    top = "\n".join(line for line in (table.get("title"), table.get("columns")) if line)
    blocks, rows, size = [], [], len(top)
    for row in table["text"].split("\n"):
        if rows and size + len(row) + 1 > TABLE_BLOCK_CHARS:
            blocks.append("\n".join([top, *rows] if top else rows))
            rows, size = [], len(top)
        rows.append(row)
        size += len(row) + 1
    return [*blocks, "\n".join([top, *rows] if top else rows)]


def whole_page(entries: List[Dict]) -> Dict:
    """
    Docling's entries of one page as one text, with the tables in their place.

    Stored apart from the text around it, a small table was seldom found, and
    the AI got a few rows where it used to get the page. On 30 questions about
    the tables of a 62-page guide the right row reached it 18 times that way,
    27 times with the quick reading, and 29 times with the page kept together.
    """
    parts: List[str] = []
    for entry in entries:
        parts += _table_blocks(entry) if entry["kind"] == "table" else [entry["text"]]
    return {"page": entries[0]["page"], "kind": "text", "text": "\n\n".join(parts)}


def combine(quick: List[Dict], better: List[Dict]) -> List[Dict]:
    """
    Docling's pages, plus what only the quick reading has: the text of a page
    Docling has nothing for or left something out of, and the tables of a page
    where Docling saw fewer. Better a sentence twice than a sentence gone.
    """
    combined: List[Dict] = []
    for page in sorted({e["page"] for e in [*quick, *better]}):
        # parse_pdf() gives a page's text first, then each table it found.
        text, *tables = [e for e in quick if e["page"] == page and e["text"].strip()] or [None]
        new = [e for e in better if e["page"] == page]
        if new:
            combined.append(whole_page(new))
        if text:
            expected = _characters([text])
            kept = sum((expected & _characters(new)).values())
            if not new or kept < MIN_KEPT_SHARE * sum(expected.values()):
                combined.append(text)
        if sum(e["kind"] == "table" for e in new) < len(tables):
            combined += tables
    return combined


def precompute_embeddings(chunks: List[Dict]) -> None:
    # Imported when needed: it loads the ML library, which would slow every start of the app.
    from retrieval.dense import precompute_embeddings as embed
    embed(chunks)


# ── The job ───────────────────────────────────────────────────────────────────

def public_state(record: dict) -> Optional[Dict]:
    """What /docs-loaded says about a file's second reading, or None."""
    state, file_id = record.get("reread"), record["file_id"]
    if state == "waiting":
        if not ready():
            return None          # switched off since: it isn't going to happen
        if file_id == _running:
            state = "reading"
    return {"state": state, "progress": _progress.get(file_id)} if state else None


def allow_starting() -> None:
    global _stopped
    _stopped = False


def stop() -> None:
    """The app is closing: end the program now. The file is read again after the restart."""
    global _stopped
    _stopped = True
    process = _process
    if process is not None:
        process.kill()


def start_next(store) -> None:
    """
    Start on the file that has waited longest, unless this process is already
    reading one. Call it on the event loop, as often as you like.
    """
    global _running
    if _running is not None or _stopped or not ready():
        return
    waiting = [r for r in store.files.values() if r.get("reread") == "waiting"]
    for record in sorted(waiting, key=lambda r: r["uploaded_at"]):
        # Longer than the stall limit, so a lease never lapses under a live job.
        if pg.db_claim_reread_job(record["file_id"], WORKER_ID, DOCLING_STALL_SECONDS + 60):
            _running = record["file_id"]
            task = asyncio.get_running_loop().create_task(_run(store, record["file_id"]))
            _tasks.add(task)
            task.add_done_callback(_tasks.discard)
            return


async def _run(store, file_id: str) -> None:
    global _running
    try:
        await _read_again(store, file_id)
    except Cancelled:
        print(f"  [Docling] {file_id}: stopped")
    except Exception as exc:
        print(f"  [WARN]  [Docling] {file_id}: {exc}. Keeping the quick reading.")
        _mark_failed(store, file_id)
    finally:
        _running = None
        _progress.pop(file_id, None)
    try:
        start_next(store)
    except Exception as exc:      # the next sync tick tries again
        print(f"  [WARN]  [Docling] Could not start the next file: {exc}")


def _mark_failed(store, file_id: str) -> None:
    if file_id not in store.files:
        return
    store.files[file_id]["reread"] = "failed"
    try:
        set_reread_state(file_id, "failed")
    except Exception as exc:
        print(f"  [WARN]  [Docling] Could not record the failure for {file_id}: {exc}")


def _still_ours(store, file_id: str) -> bool:
    if file_id not in store.files:
        return False
    try:
        return pg.db_touch_reread_job(file_id, WORKER_ID)
    except Exception as exc:      # a database blip must not throw away minutes of work
        print(f"  [WARN]  [Docling] Could not renew the lease for {file_id}: {exc}")
        return True


async def _read_again(store, file_id: str) -> None:
    record = store.files[file_id]
    filename, file_type = record["filename"], record["file_type"]
    path = persisted_path(UPLOADED_DOCS_DIR, file_id, file_type)

    # A very long file was cut off at MAX_CHUNKS_PER_FILE passages. Docling's
    # reading needs more of them for the same pages, so it gets the same pages,
    # not the same number: otherwise the better reading would lose the end.
    last_page = 0
    if record["chunk_count"] >= MAX_CHUNKS_PER_FILE:
        last_page = max(c["metadata"]["page"] for c in store.get_file_chunks(file_id))
    limit = 2 * MAX_CHUNKS_PER_FILE

    def on_progress(done: int, total: int) -> None:
        if not _still_ours(store, file_id):
            raise Cancelled()
        _progress[file_id] = (done, total)

    def work() -> List[Dict]:
        with open(path, "rb") as f:
            quick = [e for e in parse_file(f.read(), filename) if not last_page or e["page"] <= last_page]
        better = read_with_docling(path, min(DOCLING_MAX_PAGES, last_page or DOCLING_MAX_PAGES), on_progress)
        chunks = chunk_document(pages=combine(quick, better), file_id=file_id, filename=filename,
                                file_type=file_type, max_chunks=limit)
        if len(chunks) >= limit:
            raise RuntimeError(f"more than {limit} passages")
        chunks = [c for c in chunks if c["text"].strip()]
        precompute_embeddings(chunks)      # before the swap: searches wait for missing ones
        return chunks

    loop = asyncio.get_running_loop()
    chunks = await loop.run_in_executor(_executor, work)
    if not chunks:
        raise RuntimeError("no readable text")

    # As in ocr_jobs: no reload between the change in memory and in Postgres.
    with synchronizer.write_guard():
        if not _still_ours(store, file_id):
            raise Cancelled()
        before = store.files[file_id]["chunk_count"]
        if not store.replace_chunks(file_id, chunks):
            raise RuntimeError("the library is full")
        store.files[file_id]["reread"] = "done"
        print(f"  [Docling] {filename!r}: {before} passages replaced by {len(chunks)}")
        try:
            await loop.run_in_executor(None, sync_file_to_postgres, store, file_id)
        except Exception as exc:
            # Still 'waiting' in Postgres, so a restart reads it again.
            print(f"  [WARN]  [Docling] Could not save the new passages of {filename!r}: {exc}")
        if file_id not in store.files:
            delete_file_from_postgres(file_id)      # removed meanwhile; saving put it back
