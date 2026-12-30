"""
retrieval/store.py — In-memory document store with integrated BM25 index.

Fix #2 (embedding race): each add_file() embeds its document on a background
  thread of its own. wait_for_embeddings() lets callers join those threads
  before saving or searching, so no document is used while its embeddings are
  still missing.

Cleanup: ScopedDocStore and multi-tenant scoping removed (auth fully removed).
"""

import re
import threading
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set, Tuple

from rank_bm25 import BM25Okapi

from config import MAX_TOTAL_CHUNKS
from ingestion.embedder import build_bm25_index

PREVIEW_CHARS = 700   # about what fits on the page the UI draws for a document


def opening_text(file_id: str, chunks: List[dict]) -> str:
    """
    The first lines of a document, so the UI can show its real first page.

    Reads whole parent sections, not the overlapping search chunks. The order
    comes from each chunk's page and id: Postgres returns a file's chunks in no
    promised order, and the page must not change after a restart.
    """
    def position(chunk: dict) -> tuple:
        own_id = str(chunk.get("chunk_id", "")).removeprefix(file_id)
        return (chunk.get("metadata", {}).get("page") or 0, [int(n) for n in re.findall(r"\d+", own_id)])

    sections: List[str] = []
    length = 0
    for chunk in sorted(chunks, key=position):
        text = (chunk.get("metadata", {}).get("parent_text") or chunk.get("text") or "").strip()
        if not text or text in sections:
            continue
        sections.append(text)
        length += len(text)
        if length >= PREVIEW_CHARS:
            break

    text = "\n\n".join(sections)
    if len(text) <= PREVIEW_CHARS:
        return text
    return text[:PREVIEW_CHARS].rsplit(None, 1)[0] + "…"   # never half a word


class MultiDocStore:
    """
    In-memory document store with BM25 and (optional) dense search support.
    Persisted to / restored from store_state.pkl.
    """

    CURRENT_VERSION: str = "3.1"

    def __init__(self):
        self.STORE_VERSION: str           = "3.1"
        self.files: Dict[str, dict]       = {}
        self.chunks: List[dict]           = []
        self.file_hash_map: Dict[str, str] = {}   # content_hash → file_id
        self._bm25: Optional[BM25Okapi]  = None
        self._chunk_hashes: Set[str]     = set()  # SHA-256 of each chunk text
        # Documents accepted but not yet searchable (background OCR). Kept
        # apart from `files`/`chunks` so retrieval, BM25 and get_files_summary()
        # never see a document with nothing indexed. See add_pending().
        self.pending: Dict[str, dict]    = {}
        # Fix #2: each document's background embedding thread, by file_id, so we
        # can join them. A single handle only ever covered the last file added.
        self._embed_threads: Dict[str, threading.Thread] = {}

    def __getstate__(self):
        state = self.__dict__.copy()
        state["_embed_threads"] = {}
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        self._embed_threads = {}
        self.__dict__.setdefault("pending", {})

    # ── Private ────────────────────────────────────────────────────────────────

    def _rebuild_index(self) -> None:
        if self.chunks:
            self._bm25 = build_bm25_index(self.chunks)
        else:
            self._bm25 = None

    def _trigger_embedding_precompute(self, new_chunks: List[dict]) -> threading.Thread:
        """
        Start embedding precompute in a background thread and return it.

        Fix #2: add_file() keeps the thread handle so wait_for_embeddings()
        can join it before the chunks are saved, preventing the race where
        that happens before embeddings are written into the chunk dicts.
        """
        def _run():
            try:
                from retrieval.dense import precompute_embeddings
                precompute_embeddings(new_chunks)
            except Exception as exc:
                print(f"  [WARN]  [store] Embedding precompute failed: {exc}")

        t = threading.Thread(target=_run, daemon=True, name="embed-precompute")
        t.start()
        return t

    def wait_for_embeddings(self, file_id: Optional[str] = None, timeout: float = 120.0) -> None:
        """
        Block until every document is embedded, or only file_id's if given.

        Call this before searching or saving, so no document is left out. Pass
        the file_id when saving a single document, so it doesn't wait for some
        other, larger one.

        timeout limits the whole wait, however many documents it covers.
        Safe to call even when no thread has started (no-op).
        """
        if file_id is None:
            threads = list(self._embed_threads.values())   # a copy: add_file() may run meanwhile
        else:
            threads = [self._embed_threads.get(file_id)]
        running = [t for t in threads if t is not None and t.is_alive()]
        if not running:
            return

        print("  [store] Waiting for embedding precompute to finish…")
        deadline = time.monotonic() + timeout
        for t in running:
            t.join(timeout=max(0.0, deadline - time.monotonic()))

        unfinished = sum(t.is_alive() for t in running)
        if unfinished:
            print(f"  [WARN]  [store] Embedding timed out — continuing without {unfinished} document(s)' embeddings.")
        else:
            print("  [store] Embeddings ready.")

    # ── Write ──────────────────────────────────────────────────────────────────

    def add_file(
        self,
        file_id: str,
        filename: str,
        content_hash: str,
        chunks: List[dict],
        file_type: str = "txt",
        uploaded_at: Optional[str] = None,
        ocr: bool = False,
        reread: Optional[str] = None,
    ) -> Tuple[Optional[str], str]:
        """
        Add a file and its chunks; rebuild BM25 index; trigger embedding precompute.

        uploaded_at defaults to now; reloading from Postgres passes the stored
        upload time so it doesn't reset on every restart. ocr marks text that
        came from OCR (a scanned PDF). reread is where a second reading by
        Docling stands (db/schema.sql), None if none was asked for.

        Returns:
            (file_id, "ok")         – success
            (None,    "duplicate")  – hash already present
            (None,    "limit")      – would exceed MAX_TOTAL_CHUNKS
        """
        if content_hash in self.file_hash_map:
            return None, "duplicate"

        if not self.has_room_for(len(chunks)):
            return None, "limit"

        uploaded_at = uploaded_at or datetime.now(timezone.utc).isoformat()

        file_record = {
            "file_id":     file_id,
            "filename":    filename,
            "file_type":   file_type,
            "hash":        content_hash,
            "chunk_count": len(chunks),
            "uploaded_at": uploaded_at,
            "status":      "active",
            "ocr":         ocr,
            "reread":      reread,
            "preview":     opening_text(file_id, chunks),
        }

        self.files[file_id] = file_record
        self.chunks.extend(chunks)
        self.file_hash_map[content_hash] = file_id

        # Track per-chunk content hashes for global cross-doc dedup
        for chunk in chunks:
            h = chunk.get("metadata", {}).get("content_hash", "")
            if h:
                self._chunk_hashes.add(h)

        self._rebuild_index()

        # Background embedding precompute (thread tracked for wait_for_embeddings)
        self._embed_threads[file_id] = self._trigger_embedding_precompute(chunks)

        return file_id, "ok"

    def replace_chunks(self, file_id: str, chunks: List[dict]) -> bool:
        """
        Swap a file's passages for a better reading of the same file. Its
        record, upload time and place in the list stay. False (and nothing
        changed) if the library has no room for them.

        Embed the new chunks first: searches wait for missing embeddings.
        """
        others = [c for c in self.chunks if c["metadata"]["file_id"] != file_id]
        if len(others) + len(chunks) > MAX_TOTAL_CHUNKS:
            return False

        everything = others + chunks
        index = build_bm25_index(everything) if everything else None
        # Together and last, so a search on another thread has the least chance
        # of pairing the old index with the new passages.
        self.chunks, self._bm25 = everything, index
        self._chunk_hashes = {h for c in everything if (h := c["metadata"].get("content_hash", ""))}
        self._embed_threads[file_id] = self._trigger_embedding_precompute(chunks)
        self.files[file_id].update(chunk_count=len(chunks), preview=opening_text(file_id, chunks))
        return True

    def delete_file(self, file_id: str) -> bool:
        if file_id not in self.files:
            return False

        file_record  = self.files.pop(file_id)
        content_hash = file_record["hash"]
        self.file_hash_map.pop(content_hash, None)
        self._embed_threads.pop(file_id, None)   # its chunks go too: nothing left to wait for

        # Remove per-chunk hashes belonging to this file
        removed_hashes = {
            c["metadata"].get("content_hash", "")
            for c in self.chunks
            if c["metadata"]["file_id"] == file_id
        }
        self._chunk_hashes -= {h for h in removed_hashes if h}

        self.chunks = [
            c for c in self.chunks
            if c["metadata"]["file_id"] != file_id
        ]
        self._rebuild_index()
        return True

    def adopt(self, fresh: "MultiDocStore") -> None:
        """
        Replace this store's contents with *fresh*'s, IN PLACE.

        Used when another worker process changed the documents and this
        one reloads from Postgres. In place (rather than rebinding the
        module-level `store`) so every holder of this object - the OCR job
        runner, background tasks - keeps a valid reference.

        Pending records for documents that are STILL pending keep their
        local entry, so a job running in this process keeps its page
        progress across a reload.
        """
        merged_pending = {}
        for file_id, record in fresh.pending.items():
            local = self.pending.get(file_id)
            merged_pending[file_id] = local if local is not None and local["status"] == record["status"] else record

        self.files          = fresh.files
        self.chunks         = fresh.chunks
        self.file_hash_map  = fresh.file_hash_map
        self._chunk_hashes  = fresh._chunk_hashes
        self._bm25          = fresh._bm25
        self._embed_threads = fresh._embed_threads   # still embedding the chunks taken over above
        self.pending        = merged_pending

    # ── Pending (not-yet-searchable) documents ─────────────────────────────────

    def add_pending(
        self,
        file_id: str,
        filename: str,
        content_hash: str,
        file_type: str,
        status: str = "processing",
        message: str = "",
        uploaded_at: Optional[str] = None,
    ) -> dict:
        """
        Register a document whose text isn't extracted yet (a scanned PDF
        queued for OCR) or whose extraction failed. It holds its content
        hash so the same file can't be uploaded twice while it is in flight,
        but contributes nothing to retrieval.
        """
        record = {
            "file_id":     file_id,
            "filename":    filename,
            "file_type":   file_type,
            "hash":        content_hash,
            "chunk_count": 0,
            "uploaded_at": uploaded_at or datetime.now(timezone.utc).isoformat(),
            "status":      status,
            "message":     message,
            "progress":    None,   # (pages_done, pages_total) while processing
        }
        self.pending[file_id] = record
        return record

    def set_pending_state(self, file_id: str, status: str, message: str = "") -> None:
        record = self.pending.get(file_id)
        if record is not None:
            record["status"] = status
            record["message"] = message

    def remove_pending(self, file_id: str) -> bool:
        return self.pending.pop(file_id, None) is not None

    def find_pending_by_hash(self, content_hash: str) -> Optional[dict]:
        for record in self.pending.values():
            if record["hash"] == content_hash:
                return record
        return None

    def get_pending(self) -> List[dict]:
        return list(self.pending.values())

    # ── Read ───────────────────────────────────────────────────────────────────

    def get_bm25_index(self) -> Optional[BM25Okapi]:
        return self._bm25

    def get_all_chunks(self) -> List[dict]:
        return list(self.chunks)

    def get_file_chunks(self, file_id: str) -> List[dict]:
        return [c for c in self.chunks if c["metadata"]["file_id"] == file_id]

    def get_files(self) -> List[dict]:
        return list(self.files.values())

    def get_files_summary(self) -> str:
        """Return a formatted text summary of all active documents in the store."""
        if not self.files:
            return "No documents currently uploaded."
        lines = [f"[Loaded System Documents ({len(self.files)} total)]:"]
        for f in self.files.values():
            filename = f.get("filename", "Unknown")
            chunks = f.get("chunk_count", 0)
            lines.append(f"- {filename} ({chunks} chunks)")
        return "\n".join(lines)

    def get_chunk_hashes(self) -> Set[str]:
        """Return all content hashes present in the store (for cross-doc dedup)."""
        return set(self._chunk_hashes)

    def has_room_for(self, chunk_count: int) -> bool:
        return len(self.chunks) + chunk_count <= MAX_TOTAL_CHUNKS

    def total_chunks(self) -> int:
        return len(self.chunks)

    def is_empty(self) -> bool:
        return len(self.chunks) == 0

    def get_parent_text(self, parent_id: str) -> str:
        """
        Return the full parent_text for a given parent_id.
        Falls back to empty string if the parent_id is not found.
        Used by the agent loop to expand child chunks to rich LLM context.
        """
        for chunk in self.chunks:
            if chunk.get("metadata", {}).get("parent_id") == parent_id:
                return chunk["metadata"].get("parent_text", chunk.get("text", ""))
        return ""

