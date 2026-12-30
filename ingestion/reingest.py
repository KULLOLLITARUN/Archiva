"""
ingestion/reingest.py — Persists uploaded file bytes to disk and re-runs the
parse -> chunk -> index pipeline against them.

Closes the loop on the healer's REINGEST signal (agents/healer.py): today
that signal is only ever written to logs/reingestion_queue.jsonl and never
consumed. This module lets it actually trigger something.

Limitation, stated plainly: refreshing re-runs today's parser/chunker
against the ORIGINAL uploaded bytes. It cannot fetch newer external data —
if the source content itself is stale, a human still needs to upload a
newer version. What this buys you:
  (a) uploaded files now survive a restart (they previously only existed
      in memory for the duration of the upload request), and
  (b) chunking/parsing can be refreshed for all documents after a code
      change, without asking every user to re-upload.
"""

import asyncio
import os
from typing import Dict, List

from db.store_sync import synchronizer
from ingestion.chunker import chunk_document
from ingestion.parser import parse_file


def persisted_path(dir_path: str, file_id: str, file_type: str) -> str:
    """Deterministic on-disk path for a given file_id's persisted upload."""
    return os.path.join(dir_path, f"{file_id}.{file_type}")


def save_uploaded_file(content: bytes, file_id: str, file_type: str, dir_path: str) -> str:
    """Persist raw upload bytes to disk so they can be reprocessed later."""
    os.makedirs(dir_path, exist_ok=True)
    path = persisted_path(dir_path, file_id, file_type)
    with open(path, "wb") as f:
        f.write(content)
    return path


def reprocess_file(path: str, file_id: str, filename: str, file_type: str) -> List[Dict]:
    """Re-run parse + chunk against a persisted file's bytes on disk."""
    with open(path, "rb") as f:
        content = f.read()
    pages = parse_file(content, filename)
    return chunk_document(pages=pages, file_id=file_id, filename=filename, file_type=file_type)


def _read_again(path: str, file_id: str, filename: str, file_type: str, embed) -> List[Dict]:
    """The slow part, on a worker thread: leaves the store alone. [] if there is no text."""
    chunks = [c for c in reprocess_file(path, file_id, filename, file_type) if c.get("text", "").strip()]
    if chunks and embed is not None:
        try:
            embed(chunks)      # before they are searchable: searches wait for missing embeddings
        except Exception as exc:      # replace_chunks() tries again
            print(f"  [WARN]  [reingest] Could not embed {filename!r} yet: {exc}")
    return chunks


async def refresh_all_from_disk(store, dir_path: str, executor=None, embed=None, save=None) -> Dict:
    """
    Re-parse + re-chunk every active file in *store* from its persisted copy
    on disk, replacing its chunks in place. Skipped and reported, with their
    text left as it is: files with no persisted copy (e.g. uploaded before this
    feature existed), scans, and files that can't be read or don't fit.

    Files are read on *executor*, so the app keeps answering; only the event
    loop changes the store. `embed(chunks)` embeds them there too, and `await
    save(file_id)` persists each file as soon as it is replaced.

    Returns: {"refreshed": [...filenames], "skipped": [...filenames]}, and
    "sync_errors" if a save failed.
    """
    refreshed: List[str] = []
    skipped: List[str] = []
    sync_errors: List[Dict] = []
    loop = asyncio.get_running_loop()

    for file_id in list(store.files):
        record = store.files.get(file_id)
        if record is None:      # removed while an earlier file was read
            continue
        filename = record["filename"]
        file_type = record["file_type"]
        path = persisted_path(dir_path, file_id, file_type)

        # The text of a scan came from OCR, which this doesn't run: reading the
        # file again finds nothing, or only a stray page number.
        if record.get("ocr"):
            print(f"  [INFO]  [reingest] Kept the OCR text of {filename!r}")
            skipped.append(filename)
            continue

        if not os.path.exists(path):
            skipped.append(filename)
            continue

        try:
            new_chunks = await loop.run_in_executor(
                executor, _read_again, path, file_id, filename, file_type, embed)
        except Exception as exc:
            print(f"  [WARN]  [reingest] Failed to reprocess {filename!r}: {exc}")
            skipped.append(filename)
            continue

        # Looked up again: it may have been removed meanwhile, or a reload from
        # Postgres may have replaced the record.
        record = store.files.get(file_id)
        if record is None:
            continue

        # A reload between the change in memory and the save would undo it.
        with synchronizer.write_guard():
            # Never swap readable text for nothing. replace_chunks() changes nothing
            # if the library has no room; deleting the file first would lose it.
            if not new_chunks or not store.replace_chunks(file_id, new_chunks):
                why = "no room in the library" if new_chunks else "no readable text found"
                print(f"  [WARN]  [reingest] Kept {filename!r} as it was: {why}")
                skipped.append(filename)
                continue

            # This was the quick reading. A file Docling had read (or was to read)
            # goes back in its queue instead of staying downgraded.
            record["reread"] = "waiting" if record.get("reread") else None
            refreshed.append(filename)
            if save is not None:
                try:
                    await save(file_id)
                except Exception as exc:
                    sync_errors.append({"file": filename, "error": str(exc)})

    if sync_errors:
        return {"refreshed": refreshed, "skipped": skipped, "sync_errors": sync_errors}
    return {"refreshed": refreshed, "skipped": skipped}
