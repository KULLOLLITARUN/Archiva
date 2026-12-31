"""
main.py — Archiva FastAPI application (open / no-auth edition).

Auth fully removed. All endpoints are open — no login, register, or tokens.
So the start scripts listen on this computer only, and requests sent by web
pages other than Archiva's own are refused (config.ALLOWED_ORIGINS).
"""

import asyncio
import json
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.requests import Request

from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

# ── Project imports ───────────────────────────────────────────────────────────
from config import (
    GROQ_FAST, GROQ_STRONG, GROQ_QWEN, UPLOADED_DOCS_DIR, REINGESTION_QUEUE_PATH,
    MAX_UPLOAD_BYTES, SUGGESTION_MIN_SCORE, SUGGESTION_CE_TOP_N, SUGGESTION_SAME_ANSWER_MARGIN, CHAT_REQUEST_TIMEOUT_S,
    STORE_SYNC_ENABLED, STORE_SYNC_INTERVAL_S, RATE_LIMIT_STORAGE_URI, WARM_UP_ON_START,
    ALLOWED_ORIGINS,
)
from db.postgres import (
    init_db,
    db_list_all_documents, db_get_document, db_get_store_version,
    db_log_feedback, db_get_system_stats,
)
from db.store_sync import (
    load_store_from_postgres, sync_file_to_postgres, delete_file_from_postgres, delete_files_from_postgres,
    register_pending_document, synchronizer,
)
from models.schemas import (
    ChatRequest, ChatResponse, SourceRef,
    DeleteResponse, DocsLoadedResponse, HealthResponse, PageMarksRequest,
    StatsResponse, UploadResponse,
)
from retrieval.store import MultiDocStore, opening_text
from retrieval.warmup import warm_up_models
from ingestion.parser import parse_file, SUPPORTED_EXTENSIONS, compute_hash
from ingestion.chunker import chunk_document
from ingestion.pdf_page import NoSuchPage, find_marks, page_image
from ingestion.reingest import persisted_path, save_uploaded_file, refresh_all_from_disk
from ingestion import docling_jobs, ocr_jobs
from chatbot.memory import ConversationMemory, make_memory
from cache.semantic_cache import semantic_cache
from chatbot.export import to_markdown, to_pdf
from chatbot.normalizer import normalize
from chatbot.rewriter import rewrite
from chatbot.intent import detect_intent
from agents.safety import safety_check
from agents.worker import SERVICE_UNAVAILABLE_ANSWER, call_groq, is_rate_limited
from llm.groq_manager import ApiKeyProblem
from agents.validator import validate
from agents.evidence import supporting_excerpt
from agents.loop import NO_ANSWER_REASONS, run_reflection_loop, build_labeled_context
from monitor.logger import log_pipeline, get_stats

# Counters live in RATE_LIMIT_STORAGE_URI (per-process memory by default; point
# it at Redis for one limit shared by all worker processes - see config.py).
limiter = Limiter(key_func=get_remote_address, default_limits=[], storage_uri=RATE_LIMIT_STORAGE_URI)

store = MultiDocStore()
memory = ConversationMemory()

# GET /suggestions is expensive — one LLM call plus up to 16 retrieval+rerank
# checks — but every browser reload and every upload/delete re-fetches it even
# when the loaded document set hasn't actually changed. Cache the last result
# keyed by a fingerprint of the loaded file IDs: any real doc-set change
# (upload, delete, clear-all, reload) changes the fingerprint and produces a
# natural cache miss, so there's no separate invalidation path to keep in
# sync across endpoints. Single slot, not an LRU map — this is a single-
# process, single-tenant app, so there's only ever one "current" doc set.
_suggestions_cache: dict = {"fingerprint": None, "result": None}


def _suggestions_fingerprint() -> str:
    return ",".join(sorted(store.files.keys()))


# Questions asked for one document with the "Get questions" button:
# file_id -> (signature of the text they were checked against, topic cards).
# Kept apart from the cache above so another upload doesn't throw them away.
_document_questions: dict = {}


def _text_signature(file_id: str) -> int:
    return hash(tuple(c["text"] for c in store.get_file_chunks(file_id)))


def _remembered_topics() -> list:
    """The button's questions, for documents still loaded with the same text."""
    topics: list = []
    for file_id, (signature, own) in list(_document_questions.items()):
        if file_id in store.files and _text_signature(file_id) == signature:
            topics.extend(own)
        else:
            _document_questions.pop(file_id, None)   # deleted, or read again
    return topics


class _NoQuestions(Exception):
    """Why no questions could be written, in words the page can show."""


def _continue_background_jobs() -> None:
    """Take over OCR jobs whose owner died, and start the next PDF waiting for Docling."""
    ocr_jobs.resume_interrupted(store)
    docling_jobs.start_next(store)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global store, memory

    # Apply the Postgres schema (idempotent)
    init_db()

    # Read the document-set version BEFORE loading the data, so a change
    # that lands mid-load is caught by the next sync tick, never missed.
    try:
        loaded_version = db_get_store_version()
    except Exception:
        loaded_version = 0

    # Load the store from Postgres — replaces the old store_state.pkl load.
    # No STORE_VERSION migration concern here: every call reconstructs a
    # fresh MultiDocStore from source data (documents + chunks), never
    # deserializes an old pickled instance, so there's nothing to be
    # version-mismatched with.
    try:
        store = load_store_from_postgres()
        print(f"[OK] Store loaded from Postgres: {store.total_chunks()} chunks across {len(store.files)} file(s)")
    except Exception as e:
        store = MultiDocStore()
        print(f"[Warn] Could not load store from Postgres ({e}). Starting empty.")

    # Multi-process: keep this worker's in-memory store in step with Postgres.
    # Each tick also lets this worker pick up background jobs nobody is doing.
    synchronizer.attach(
        store, loaded_version,
        on_change=semantic_cache.clear,   # cached answers may cite changed documents
        on_tick=_continue_background_jobs,
    )

    # Finish the background jobs a previous run was killed in the middle of.
    docling_jobs.allow_starting()
    try:
        _continue_background_jobs()
    except Exception as e:
        print(f"[Warn] Could not resume background jobs ({e}).")

    memory = make_memory()

    sync_task = (
        asyncio.create_task(synchronizer.run(STORE_SYNC_INTERVAL_S))
        if STORE_SYNC_ENABLED else None
    )
    # Fire-and-forget: the server takes requests immediately; a question that
    # arrives mid-warm-up waits on the models' own load lock (no double load).
    if WARM_UP_ON_START:
        asyncio.get_running_loop().run_in_executor(None, warm_up_models)

    try:
        yield
    finally:
        docling_jobs.stop()
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="Archiva", version="5.0.0", lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RefuseOtherWebsites:
    """
    Refuse requests sent by a web page that isn't in ALLOWED_ORIGINS.

    CORS alone only stops another page from reading the reply: its upload would
    still be carried out. Browsers name the page in the Origin header; tools
    such as curl send none and are not affected.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            origin = Request(scope).headers.get("origin")
            if origin is not None and origin not in ALLOWED_ORIGINS:
                refused = JSONResponse(
                    {"detail": "This web page may not use Archiva. Add its address to ALLOWED_ORIGINS in .env to allow it."},
                    status_code=403,
                )
                return await refused(scope, receive, send)
        await self.app(scope, receive, send)


app.add_middleware(RefuseOtherWebsites)


# ── Shared helpers ────────────────────────────────────────────────────────────

# The model cites inline as "[Source: file.pdf, page 1]" (or 【...】).
_CITATION_RE = re.compile(r"[\[【]\s*Source:([^\]】]*)[\]】]", re.IGNORECASE)
# Models swap in look-alike characters when they copy a filename: non-breaking
# hyphens ("A4‑S1‑GST‑Invoice") and narrow/no-break spaces.
_DASH_LIKE_RE  = re.compile(r"[‐-―−]")
_SPACE_LIKE_RE = re.compile(r"[\s  ]+")


def _normalize_citation_text(text: str) -> str:
    return _SPACE_LIKE_RE.sub(" ", _DASH_LIKE_RE.sub("-", text)).lower()


def _cited_chunks(answer: str, chunks: list) -> list:
    """
    The chunks whose file the answer actually cites.

    Every chunk sent to the model used to be returned as a source, so an
    answer drawn from one invoice showed chips for two unrelated PDFs that
    merely sat in the context. An answer with no citation we can match keeps
    the full list, so a source is never silently lost.
    """
    citations = [_normalize_citation_text(c) for c in _CITATION_RE.findall(answer or "")]
    if not citations:
        return chunks
    cited = [
        c for c in chunks
        if any(_normalize_citation_text(c["metadata"]["filename"]) in cit for cit in citations)
    ]
    return cited or chunks


def _build_sources(chunks: list, answer: str = "") -> list:
    """
    One source per section the model read, with the part of it that contains
    what the answer states (see agents/evidence.py).

    Search can find several pieces of the same section. The model was given
    that section once (agents/loop.py _select_context_chunks), so it is one
    source here too, not the same passage listed twice.
    """
    sources, seen = [], set()
    for c in _cited_chunks(answer, chunks):
        section_id = c["metadata"].get("parent_id")
        if section_id and section_id in seen:
            continue
        seen.add(section_id)
        sources.append({
            "filename": c["metadata"]["filename"],
            "page":     c["metadata"]["page"],
            # _context_text is what the model was shown, which is also what
            # reflection.py and validator.py check the answer against.
            "text":     supporting_excerpt(c.get("_context_text") or c["text"], answer, c["text"]),
            "score":    round(c["score"], 4),
            "file_id":  c["metadata"].get("file_id"),
        })
    return sources


def _sample_for_suggestions(all_chunks: list, total: int = 30) -> list:
    """
    Select up to `total` chunks to seed the /suggestions prompt: balanced
    across files, and within each file spread evenly across its full length
    rather than just its first few chunks.

    The old version round-robinned files but walked each file's chunk list
    front-to-back, so for a small number of large documents it only ever
    sampled their opening chunks — a 40-page handbook's suggestions would
    skew entirely toward whatever's on page 1, never seeing its later
    sections. Picking evenly-spaced indices per file fixes that while
    keeping the same per-file balance.
    """
    by_file: dict = {}
    for c in all_chunks:
        fid = c["metadata"].get("file_id", "x")
        by_file.setdefault(fid, []).append(c)

    if not by_file:
        return []

    per_file = max(1, total // len(by_file))

    def _evenly_spaced(chunks: list, k: int) -> list:
        n = len(chunks)
        if n <= k:
            return chunks
        return [chunks[i * n // k] for i in range(k)]

    per_file_samples = [_evenly_spaced(chunks, per_file) for chunks in by_file.values()]

    # Round-robin interleave across files so no single document dominates
    # the sample just for having more chunks.
    interleaved = []
    iters = [iter(v) for v in per_file_samples]
    while iters:
        next_iters = []
        for it in iters:
            try:
                interleaved.append(next(it))
                next_iters.append(it)
            except StopIteration:
                pass
        iters = next_iters

    return interleaved[:total]


def _build_log_payload(request_id, query, safety, loop_result, intent, elapsed, flagged):
    return {
        "request_id":           request_id,
        "query":                query,
        "safety_decision":      safety["reason"],
        "retrieval_scores":     [c["score"] for c in loop_result.get("chunks", [])],
        "model_used":           loop_result.get("model_used", "none"),
        "intent":               intent,
        "latency_ms":           elapsed,
        "flagged":              flagged,
        "attempts":             loop_result.get("attempts", 1),
        "reflected":            loop_result.get("reflected", False),
        "reflection_reason":    loop_result.get("reflection_reason", "not_reflected"),
        "confidence":           loop_result.get("confidence", 1.0),
        "search_queries":       loop_result.get("search_queries", []),
        "retrieval_latency_ms": loop_result.get("retrieval_latency_ms", 0),
        "reranker_scores":      loop_result.get("reranker_scores", []),
        "failure_type":         loop_result.get("failure_type", "NONE"),
        "tokens_used":          loop_result.get("tokens_used", 0),
        "healing_action":       loop_result.get("healing_action", "NONE"),
    }


# ── Chat endpoints ────────────────────────────────────────────────────────────

@app.post("/chat", response_model=ChatResponse)
@limiter.limit("20/minute")
async def chat(
    request: Request,
    body: ChatRequest,
) -> ChatResponse:
    t_start    = time.time()
    request_id = str(uuid.uuid4())
    event_loop = asyncio.get_event_loop()

    raw_query = normalize(body.message)
    query     = rewrite(raw_query, memory, body.session_id)
    intent    = detect_intent(query)
    safety    = safety_check(query)

    if not safety["safe"]:
        elapsed = int((time.time() - t_start) * 1000)
        return ChatResponse(
            answer="Query not allowed. Please rephrase.",
            sources=[], intent=intent, model_used="none",
            latency_ms=elapsed, flagged=True,
        )

    if store.is_empty():
        elapsed = int((time.time() - t_start) * 1000)
        return ChatResponse(
            answer="No documents loaded yet. Upload a document first.",
            sources=[], intent=intent, model_used="none",
            latency_ms=elapsed, flagged=False,
        )

    try:
        loop_result = await asyncio.wait_for(
            event_loop.run_in_executor(None, run_reflection_loop, query, store, intent, None),
            timeout=CHAT_REQUEST_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        # Note: this bounds the HTTP response, not the underlying thread —
        # Python threads can't be forcibly killed, so the reflection loop
        # keeps running in the executor's thread pool until it naturally
        # finishes. This still achieves the goal (the caller isn't left
        # hanging, and a single stuck request can't hold this connection
        # open forever); it just isn't true cancellation.
        elapsed = int((time.time() - t_start) * 1000)
        return ChatResponse(
            answer="Request timed out. Please try again.",
            sources=[], intent=intent, model_used="none",
            latency_ms=elapsed, flagged=False,
        )

    answer     = loop_result["answer"]
    top_chunks = loop_result["chunks"]
    model_id   = loop_result["model_used"]

    validation = validate(answer, top_chunks, query)
    flagged    = validation["flagged"]
    sources    = [SourceRef(**s) for s in _build_sources(top_chunks, answer)]

    # Store the ORIGINAL query, not the rewritten/anchored one - otherwise
    # each follow-up's anchor text (which already embeds the prior question
    # and answer) would get baked into memory as "the question", and the
    # next follow-up would anchor to THAT, compounding wrapper text turn
    # over turn instead of resolving cleanly against what the user actually
    # asked each time.
    elapsed = int((time.time() - t_start) * 1000)
    if _produced_answer(loop_result):
        memory.add(body.session_id, raw_query, answer, sources, intent,
                   checks=_answer_checks(loop_result, model_id, elapsed, flagged))
        asyncio.create_task(_async_log_feedback(
            query,
            loop_result.get("failure_type", "NONE"),
            loop_result.get("healing_action", "NONE"),
            not flagged,
        ))
    asyncio.create_task(log_pipeline(
        _build_log_payload(request_id, query, safety, loop_result, intent, elapsed, flagged)
    ))

    return ChatResponse(
        answer=answer, sources=sources, intent=intent, model_used=model_id,
        latency_ms=elapsed, flagged=flagged,
        attempts=loop_result.get("attempts", 1),
        reflected=loop_result.get("reflected", False),
        reflection_reason=loop_result.get("reflection_reason", "not_reflected"),
        confidence=loop_result.get("confidence", 1.0),
        search_queries=loop_result.get("search_queries", []),
        failure_type=loop_result.get("failure_type"),
        retrieval_latency_ms=loop_result.get("retrieval_latency_ms", 0),
        reranker_scores=loop_result.get("reranker_scores", []),
        tokens_used=loop_result.get("tokens_used", 0),
    )


@app.post("/chat/stream")
@limiter.limit("20/minute")
async def chat_stream(
    request: Request,
    body: ChatRequest,
) -> StreamingResponse:
    t_start    = time.time()
    event_loop = asyncio.get_event_loop()

    raw_query = normalize(body.message)
    query     = rewrite(raw_query, memory, body.session_id)
    intent    = detect_intent(query)
    safety    = safety_check(query)

    async def _error_stream(msg: str):
        payload = json.dumps({
            "token": msg, "done": True, "sources": [], "intent": intent,
            "model_used": "none", "latency_ms": 0,
            "attempts": 1, "reflected": False,
            "reflection_reason": "error", "confidence": 0.0,
        })
        yield f"data: {payload}\n\n"

    if not safety["safe"]:
        return StreamingResponse(_error_stream("Query not allowed. Please rephrase."),
                                 media_type="text/event-stream")

    if store.is_empty():
        return StreamingResponse(_error_stream("No documents loaded. Upload a document first."),
                                 media_type="text/event-stream")

    try:
        loop_result = await asyncio.wait_for(
            event_loop.run_in_executor(None, run_reflection_loop, query, store, intent, None),
            timeout=CHAT_REQUEST_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        # See /chat's identical try/except for why this bounds the response,
        # not the underlying executor thread.
        return StreamingResponse(_error_stream("Request timed out. Please try again."),
                                 media_type="text/event-stream")

    answer     = loop_result["answer"]
    top_chunks = loop_result["chunks"]
    model_id   = loop_result["model_used"]
    sources    = _build_sources(top_chunks, answer)

    async def event_generator():
        # ── Stream the already-computed answer token-by-token ─────────────
        # Fix #1: The reflection loop already did retrieval + generation +
        # validation. We stream the pre-computed answer in word-sized chunks
        # so the UI feels live — no second Groq call needed.
        CHUNK_SIZE = 4   # characters per SSE token event (feels smooth)
        for i in range(0, len(answer), CHUNK_SIZE):
            token = answer[i : i + CHUNK_SIZE]
            yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
            await asyncio.sleep(0)   # yield control so FastAPI can flush

        # ── Final metadata frame ───────────────────────────────────────────
        elapsed     = int((time.time() - t_start) * 1000)
        validation  = validate(answer, top_chunks, query)
        source_refs = [SourceRef(**s) for s in sources]
        # See /chat above: store the original query, not the rewritten one,
        # so anchors don't compound turn over turn.
        if _produced_answer(loop_result):
            memory.add(body.session_id, raw_query, answer, source_refs, intent,
                       checks=_answer_checks(loop_result, model_id, elapsed, validation["flagged"]))
            asyncio.create_task(_async_log_feedback(
                query,
                loop_result.get("failure_type", "NONE"),
                loop_result.get("healing_action", "NONE"),
                not validation["flagged"],
            ))
        asyncio.create_task(log_pipeline(
            _build_log_payload(str(uuid.uuid4()), query, safety,
                               loop_result, intent, elapsed, validation["flagged"])
        ))

        final = json.dumps({
            "token": "", "done": True, "sources": sources,
            "intent": intent, "model_used": model_id, "latency_ms": elapsed,
            "flagged": validation["flagged"],
            "attempts":               loop_result.get("attempts", 1),
            "reflected":              loop_result.get("reflected", False),
            "reflection_reason":      loop_result.get("reflection_reason", "not_reflected"),
            "confidence":             round(loop_result.get("confidence", 1.0), 3),
            "search_queries":         loop_result.get("search_queries", []),
            "failure_type":           loop_result.get("failure_type"),
            "retrieval_latency_ms":   loop_result.get("retrieval_latency_ms", 0),
            "reranker_scores":        loop_result.get("reranker_scores", []),
            "tokens_used":            loop_result.get("tokens_used", 0),
        })
        yield f"data: {final}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


async def _async_log_feedback(query, failure_type, fix_applied, success):
    try:
        db_log_feedback(str(uuid.uuid4()), query, failure_type, fix_applied, success)
    except Exception:
        pass


# ── Upload / File management ──────────────────────────────────────────────────

@app.post("/upload", response_model=UploadResponse)
@limiter.limit("10/minute")
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
) -> UploadResponse:
    from pathlib import Path
    filename = file.filename or "upload"
    ext = Path(filename).suffix.lower()

    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '{ext}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )

    content = await file.read()

    # Reject oversized uploads before spending any parse/chunk/embed work
    # on a file we're going to refuse anyway. See config.py's
    # "Large-file guards" section for why this and MAX_INGEST_CHARS are
    # two separate bounds.
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"File too large ({len(content):,} bytes). "
                f"Maximum allowed is {MAX_UPLOAD_BYTES:,} bytes."
            ),
        )

    loop = asyncio.get_running_loop()
    content_hash = await loop.run_in_executor(None, compute_hash, content)

    known = _already_here(content_hash, filename)
    if known is not None:
        return known

    file_id   = str(uuid.uuid4())
    file_type = ext.lstrip(".")

    # Up to a minute of work for a long PDF: on the event loop it left every other
    # request unanswered until it was done.
    try:
        chunks = await loop.run_in_executor(
            _upload_reader, _read_upload, content, filename, file_id, file_type)
    except _UnreadableUpload as exc:
        return UploadResponse(filename=filename, file_id="", chunk_count=0,
                              status="error", message=str(exc))

    # The same file may have arrived twice at once: the first is in by now.
    known = _already_here(content_hash, filename)
    if known is not None:
        return known

    if not chunks:
        # A PDF with no extractable text is a scan. OCR takes too long to run
        # inside this request, so queue it as a background job instead.
        if ext == ".pdf" and ocr_jobs.ocr_ready():
            return _queue_ocr_job(content, file_id, filename, file_type, content_hash)
        if not content.strip():
            message = "The file is empty."
        elif ext == ".pdf":
            message = ("No readable text extracted. This looks like a scanned PDF, but OCR is unavailable "
                       "(install rapidocr-onnxruntime and pypdfium2, or set OCR_ENABLED=true).")
        elif ext in (".docx", ".html", ".htm"):
            message = "No readable text extracted. Text inside pictures can't be read from this type of file."
        else:
            message = "No readable text extracted."
        return UploadResponse(filename=filename, file_id="", chunk_count=0,
                              status="error",
                              message=message)

    # The document is in memory from add_file() and in Postgres a few awaits
    # later: a reload from Postgres in between would drop it again.
    with synchronizer.write_guard():
        # On the event loop, like every change to the store.
        _, add_status = store.add_file(
            file_id=file_id, filename=filename, content_hash=content_hash,
            chunks=chunks, file_type=file_type,
        )

        if add_status == "limit":
            return UploadResponse(filename=filename, file_id="", chunk_count=0,
                                  status="limit", message="Store is full.")

        # Persist the raw bytes so /admin/reingestion-queue/process can later
        # re-parse + re-chunk this file. Non-fatal: the upload already succeeded
        # in-memory/in-store even if this write fails.
        try:
            await loop.run_in_executor(
                None, save_uploaded_file, content, file_id, file_type, UPLOADED_DOCS_DIR)
            # Searchable from here on. Docling reads the saved copy again later.
            if ext == ".pdf" and docling_jobs.ready() and file_id in store.files:
                store.files[file_id]["reread"] = "waiting"
        except Exception as exc:
            print(f"[WARN] Failed to persist uploaded file {filename!r} for reingestion: {exc}")

        try:
            kept = await _save_added_file(file_id)
        except Exception as exc:
            return UploadResponse(filename=filename, file_id=file_id, chunk_count=len(chunks),
                                  status="error",
                                  message=f"Indexed but failed to persist to database: {exc}")

        if not kept:
            return UploadResponse(filename=filename, file_id="", chunk_count=0, status="error",
                                  message="The file was removed before its upload finished.")

    try:
        docling_jobs.start_next(store)
    except Exception as exc:      # the next sync tick tries again
        print(f"[WARN] Could not start the second reading of {filename!r}: {exc}")

    return UploadResponse(filename=filename, file_id=file_id, chunk_count=len(chunks),
                          status="ok", message=f"Successfully indexed {len(chunks)} chunks.")


async def _save_added_file(file_id: str) -> bool:
    """
    Write a file that is in memory to Postgres, off the event loop. False if it
    was removed (e.g. "clear all") meanwhile. Call inside write_guard().
    """
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, sync_file_to_postgres, store, file_id)
    if file_id in store.files:
        return True
    # The save may have come after the removal, and would bring the document
    # back on a restart.
    try:
        await loop.run_in_executor(None, delete_file_from_postgres, file_id)
    except Exception as exc:
        print(f"[WARN] Failed to persist deletion of {file_id!r}: {exc}")
    return False


def _already_here(content_hash: str, filename: str) -> Optional[UploadResponse]:
    """The reply for a file the library already has or is reading, else None."""
    if content_hash in store.file_hash_map:
        existing_id = store.file_hash_map[content_hash]
        return UploadResponse(filename=filename, file_id=existing_id,
                              chunk_count=0, status="duplicate",
                              message="File already exists in the store.")

    pending_dup = store.find_pending_by_hash(content_hash)
    if pending_dup is not None:
        if pending_dup["status"] == "processing":
            return UploadResponse(filename=filename, file_id=pending_dup["file_id"],
                                  chunk_count=0, status="duplicate",
                                  message="This file is already being processed (OCR).")
        # An earlier OCR attempt failed: drop it so this re-upload is a clean retry
        # (its row would otherwise hold the content hash and block the new one).
        store.remove_pending(pending_dup["file_id"])
        try:
            delete_file_from_postgres(pending_dup["file_id"])
        except Exception as exc:
            print(f"[WARN] Failed to clear failed OCR record {pending_dup['file_id']!r}: {exc}")
    return None


class _UnreadableUpload(Exception):
    """The file couldn't be parsed or chunked; the message is for the user."""


# One file at a time: several at once would compete with questions for the processor.
_upload_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="upload")


# One /reload or re-reading of the stored files at a time: a second one waits,
# and then finds nothing left to do.
_library_job = asyncio.Lock()
_times_cleared = 0      # lets a running /reload notice that the library was cleared


def precompute_embeddings(chunks: list) -> None:
    # Imported here: loading the library takes about 8 s, and would hold up the start.
    from retrieval.dense import precompute_embeddings as embed
    embed(chunks)


def _read_upload(content: bytes, filename: str, file_id: str, file_type: str) -> list:
    """
    The slow part of an upload, on a worker thread: read, chunk and embed.
    Leaves the store alone, which only the event loop changes. [] if the file
    has no text.
    """
    try:
        pages = parse_file(content, filename)
    except Exception as exc:
        raise _UnreadableUpload(f"Parse error: {exc}") from exc
    try:
        chunks = chunk_document(pages=pages, file_id=file_id, filename=filename, file_type=file_type)
    except Exception as exc:
        raise _UnreadableUpload(f"Chunking error: {exc}") from exc
    chunks = [c for c in chunks if c.get("text", "").strip()]

    if chunks and store.has_room_for(len(chunks)):
        try:
            # Before the file is added: searches wait for missing embeddings.
            precompute_embeddings(chunks)
        except Exception as exc:      # add_file() tries again
            print(f"[WARN] Could not embed {filename!r} yet: {exc}")
    return chunks


def _queue_ocr_job(content: bytes, file_id: str, filename: str, file_type: str,
                   content_hash: str) -> UploadResponse:
    """
    Accept a scanned PDF as a pending document and start its OCR job.

    The raw bytes are persisted first: a restart mid-job resumes from that
    copy (ocr_jobs.resume_interrupted), so failing to save it fails the
    upload up front rather than promising work that could silently vanish.
    """
    try:
        save_uploaded_file(content, file_id, file_type, UPLOADED_DOCS_DIR)
    except Exception as exc:
        return UploadResponse(filename=filename, file_id="", chunk_count=0, status="error",
                              message=f"Could not save the file for OCR: {exc}")

    store.add_pending(file_id, filename, content_hash, file_type, message="Queued for OCR")
    try:
        register_pending_document(file_id, filename, file_type, content_hash)
        if not ocr_jobs.claim(file_id):   # take the lease so no other worker starts the same job
            raise RuntimeError("could not take the OCR lease")
    except Exception as exc:
        store.remove_pending(file_id)
        return UploadResponse(filename=filename, file_id="", chunk_count=0, status="error",
                              message=f"Could not record the document for OCR: {exc}")

    ocr_jobs.submit(store, file_id, content)
    return UploadResponse(
        filename=filename, file_id=file_id, chunk_count=0, status="processing",
        message="Scanned PDF detected - running OCR in the background. "
                "It becomes searchable when processing finishes.",
    )


@app.delete("/files/{file_id}", response_model=DeleteResponse)
@limiter.limit("20/minute")
async def delete_file(request: Request, file_id: str) -> DeleteResponse:
    doc = db_get_document(file_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="File not found.")

    # A document still being OCR'd lives in store.pending, not store.files;
    # removing it also cancels its job at the next page boundary.
    deleted = store.delete_file(file_id) or store.remove_pending(file_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"File '{file_id}' not found in store.")

    try:
        delete_file_from_postgres(file_id)
    except Exception as exc:
        return DeleteResponse(file_id=file_id, deleted=True,
                              message=f"Deleted from memory but failed to persist: {exc}")

    return DeleteResponse(file_id=file_id, deleted=True,
                          message="File and all its chunks removed successfully.")


def _from_uploaded_pdf(file_id: str, read, *args):
    """What *read(path, *args)* returns for the stored upload of a PDF in the library."""
    # Only ids in the library: a removed document's upload is still on disk, but
    # it must not stay readable. It also keeps other paths out.
    record = store.files.get(file_id)
    if record is None:
        raise HTTPException(status_code=404, detail="This document is no longer in the library.")
    if record["file_type"] != "pdf":
        raise HTTPException(status_code=404, detail="Only PDFs have pages to open.")
    path = persisted_path(UPLOADED_DOCS_DIR, file_id, "pdf")
    if not os.path.exists(path):      # added from test_docs/, which keeps no copy
        raise HTTPException(status_code=404, detail="The original PDF was not kept, so its pages can’t be shown.")
    try:
        return read(path, *args)
    except NoSuchPage:
        raise HTTPException(status_code=404, detail="The PDF has no such page.")
    except Exception as exc:
        print(f"  [WARN]  [pdf page] {file_id}: {exc}")
        raise HTTPException(status_code=422, detail="This page could not be drawn.")


# Plain functions, not async: drawing a page takes a moment, and FastAPI runs
# these on a thread, so answers being streamed don't stop meanwhile.
@app.get("/files/{file_id}/pages/{number}")
@limiter.limit("120/minute")
def get_pdf_page(request: Request, file_id: str, number: int) -> Response:
    """A page of an uploaded PDF, as a PNG."""
    return Response(_from_uploaded_pdf(file_id, page_image, number), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=600"})


@app.post("/files/{file_id}/pages/{number}/marks")
@limiter.limit("120/minute")
def find_pdf_page_marks(request: Request, file_id: str, number: int, passage: PageMarksRequest) -> dict:
    """Where a cited passage's marked words are on that page (see ingestion/pdf_page.py)."""
    return _from_uploaded_pdf(file_id, find_marks, number, [(p.text, p.mark) for p in passage.parts])


def _page_being_read(file_id: str, reread: Optional[dict]) -> Optional[dict]:
    """
    The page the second reading has reached and its text as first read, so the
    UI can show that page instead of the first one all along. Else None.
    """
    if not reread or reread["state"] != "reading" or not reread["progress"]:
        return None
    page = max(1, reread["progress"][0])
    chunks = [c for c in store.get_file_chunks(file_id) if c["metadata"].get("page") == page]
    return {"page": page, "text": opening_text(file_id, chunks)}


@app.get("/docs-loaded", response_model=DocsLoadedResponse)
async def docs_loaded() -> DocsLoadedResponse:
    """Return all documents currently loaded in the store."""
    store_files = store.get_files()
    pending_files = [
        {
            "file_id":     f["file_id"],
            "filename":    f["filename"],
            "chunk_count": 0,
            "uploaded_at": f["uploaded_at"],
            "status":      f["status"],        # "processing" | "failed"
            "message":     f["message"],
            "progress":    f["progress"],      # [pages_done, pages_total] or null
        }
        for f in store.get_pending()
    ]
    if store_files or pending_files:
        files = [
            {
                "file_id":     f["file_id"],
                "filename":    f["filename"],
                "chunk_count": f["chunk_count"],
                "uploaded_at": f["uploaded_at"],
                "status":      "ready",
                "ocr":         f.get("ocr", False),   # read from a scan
                "preview":     f.get("preview", ""),  # its first lines
                "reread":      (reread := docling_jobs.public_state(f)),   # second reading by Docling, or null
                "reading_page": _page_being_read(f["file_id"], reread),
            }
            for f in store_files if f.get("status") == "active"
        ]
    else:
        db_docs = db_list_all_documents()
        live_rows = [row for row in db_docs if not row["is_deleted"]]
        files = [
            {
                "file_id":     row["id"],
                "filename":    row["filename"],
                "chunk_count": row["chunk_count"],
                "uploaded_at": row["upload_time"],
                "status":      "ready",
                "ocr":         row["ocr"],
            }
            for row in live_rows if row["status"] == "ready"
        ]
        pending_files = [
            {
                "file_id":     row["id"],
                "filename":    row["filename"],
                "chunk_count": 0,
                "uploaded_at": row["upload_time"],
                "status":      row["status"],
                "message":     row["status_message"] or "",
                "progress":    None,
            }
            for row in live_rows if row["status"] != "ready"
        ]
    # Only searchable documents count toward the totals; pending ones are
    # listed (so the UI can show progress / failures) but not counted.
    return DocsLoadedResponse(
        files=files + pending_files,
        total_files=len(files),
        total_chunks=sum(f["chunk_count"] for f in files),
    )



@app.post("/reload")
@limiter.limit("5/minute")
async def reload_docs(request: Request) -> dict:
    """Re-index all files in test_docs/."""
    from pathlib import Path

    docs_dir = Path("test_docs")
    if not docs_dir.exists():
        docs_dir.mkdir(parents=True)
        return {"status": "no_docs", "message": "test_docs/ created — upload files first."}

    doc_files = sorted(
        p for p in docs_dir.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )

    loop = asyncio.get_running_loop()
    loaded = skipped = failed = 0
    log: list = []

    def read(filepath):
        content = filepath.read_bytes()
        return content, compute_hash(content)

    async with _library_job:
        clears = _times_cleared
        for filepath in doc_files:
            filename = filepath.name
            try:
                content, content_hash = await loop.run_in_executor(None, read, filepath)
            except Exception as exc:
                log.append({"file": filename, "status": "error", "msg": str(exc)}); failed += 1; continue

            if len(content) > MAX_UPLOAD_BYTES:
                log.append({"file": filename, "status": "error",
                           "msg": f"too large ({len(content):,} bytes, max {MAX_UPLOAD_BYTES:,})"})
                failed += 1; continue

            if content_hash in store.file_hash_map:
                log.append({"file": filename, "status": "skipped", "msg": "duplicate"}); skipped += 1; continue

            file_id   = str(uuid.uuid4())
            file_type = filepath.suffix.lower().lstrip(".")

            try:
                chunks = await loop.run_in_executor(
                    _upload_reader, _read_upload, content, filename, file_id, file_type)
            except _UnreadableUpload as exc:
                log.append({"file": filename, "status": "error", "msg": str(exc)}); failed += 1; continue

            if _times_cleared != clears:
                # Carrying on would fill the library the user has just emptied.
                log.append({"file": filename, "status": "stopped", "msg": "the library was cleared"}); break

            if not chunks:
                log.append({"file": filename, "status": "error", "msg": "no chunks"}); failed += 1; continue

            with synchronizer.write_guard():
                _, add_status = store.add_file(file_id=file_id, filename=filename,
                                               content_hash=content_hash, chunks=chunks, file_type=file_type)
                if add_status == "duplicate":
                    log.append({"file": filename, "status": "skipped", "msg": "duplicate"}); skipped += 1; continue
                if add_status != "ok":
                    log.append({"file": filename, "status": "limit"}); break
                try:
                    kept = await _save_added_file(file_id)
                except Exception as exc:
                    log.append({"file": filename, "status": "error",
                                "msg": f"indexed but not saved to the database: {exc}"}); failed += 1; continue
            if kept:
                log.append({"file": filename, "status": "ok", "chunks": len(chunks)}); loaded += 1
            else:
                log.append({"file": filename, "status": "skipped", "msg": "removed meanwhile"}); skipped += 1

    return {"status": "done", "loaded": loaded, "skipped": skipped, "failed": failed,
            "total_files": len(store.files), "total_chunks": store.total_chunks(), "log": log}


# ── Dynamic Suggestions Agent ─────────────────────────────────────────────────

def _suggestion_prompt(cards: int) -> str:
    return (
        "You are a document intelligence agent. Analyse the provided document excerpts "
        "and identify the most important, distinct themes or areas a user would want to explore. "
        "For each theme, generate a topic card.\n\n"
        "Rules:\n"
        f"- Create EXACTLY {cards} topic cards.\n"
        "- Each card must be SPECIFIC to the actual content of these documents — "
        "  do NOT use generic labels like 'Overview' or 'Summary'.\n"
        "- Each card has: label (2-4 words), icon (single emoji), color (hex), "
        "  and prompts (array of exactly 4 specific questions about this topic).\n"
        "- Questions must be answerable from the documents — be precise, not vague.\n"
        "- The name in brackets before an excerpt is its document. Include questions "
        "  about every document, as far as the number of questions allows.\n"
        "- Return ONLY valid JSON (no markdown, no explanation):\n\n"
        '[\n'
        '  {\n'
        '    "label": "Topic Name",\n'
        '    "icon": "📊",\n'
        '    "color": "#c98f3f",\n'
        '    "prompts": ["question 1", "question 2", "question 3", "question 4"]\n'
        '  }\n'
        ']\n\n'
        "Use a variety of colours from: #c98f3f #7fae8a #c17a4a #8fb4c2 #bd6b5c #c9a24a #a68a64 #6f8f7a"
    )



def _ask_for_topics(prompt: str) -> list:
    """
    The model's topic cards. The second model is asked when the first fails.

    call_groq() returns an apology instead of raising when it gives up, so that
    text has to be treated as a failure here, or the backup is never tried.
    """
    reason = "The AI service could not be reached."
    for model_id in (GROQ_QWEN, GROQ_STRONG):
        try:
            raw = call_groq(model_id, prompt, "")
        except ApiKeyProblem as exc:
            raise _NoQuestions(str(exc)) from exc   # the other model uses the same key
        except Exception as exc:
            print(f"  [WARN]  [suggestions] {model_id} failed: {exc}")
            reason = "The AI service returned an error."
            continue
        if raw == SERVICE_UNAVAILABLE_ANSWER:
            reason = ("The AI service has reached its usage limit. Try again later."
                      if is_rate_limited(model_id) else "The AI service could not be reached.")
            continue
        match = re.search(r"\[.*\]", re.sub(r"```(?:json)?|```", "", raw), re.DOTALL)
        try:
            topics = json.loads(match.group()) if match else None
        except ValueError:
            topics = None
        if isinstance(topics, list):
            return topics
        reason = "The AI service sent a reply that could not be read."
    raise _NoQuestions(reason)


def _clean_topics(topics: list, cards: int) -> list:
    # Deep/saturated so these are still legible as text on the light
    # "Modern Parchment" palette (frontend/src/styles.css) — the old
    # values were tuned for a dark background and read as washed-out
    # pastel there.
    ALLOWED_COLORS = {"#8b4a12","#3f7350","#9c5a28","#3d6b78",
                      "#a1483a","#8a5d14","#6b5638","#3d5c48"}
    COLOR_CYCLE = list(ALLOWED_COLORS)
    clean = []
    for i, t in enumerate(topics[:cards]):
        if not isinstance(t, dict):
            continue
        label   = str(t.get("label", f"Topic {i+1}"))[:30]
        icon    = str(t.get("icon", "📄"))[:4]
        color   = t.get("color", COLOR_CYCLE[i % len(COLOR_CYCLE)])
        if color not in ALLOWED_COLORS:
            color = COLOR_CYCLE[i % len(COLOR_CYCLE)]
        prompts = [str(p) for p in t.get("prompts", []) if isinstance(p, str)][:4]
        if not prompts:
            continue
        clean.append({"label": label, "icon": icon, "color": color, "prompts": prompts})
    return clean


def _answerable_topics(clean: list, file_id: str | None = None) -> list:
    """
    Drop every question the store can't answer: a real retrieve + rerank for
    each, over all documents or only *file_id*. Without this the page offers
    questions that end in "Not found in the document". CPU-bound, so callers
    run it off the event loop.
    """
    from retrieval.search import hybrid_retrieve
    from retrieval.reranker import rerank as _rerank

    def _best_match(question: str) -> tuple[bool, str | None, list]:
        """(answerable, file name of the best passage - None when not known,
        other files that answer it about as well)."""
        try:
            scope = {"file_ids": [file_id]} if file_id else {}
            candidates = hybrid_retrieve(question, store, top_k=SUGGESTION_CE_TOP_N, **scope)
            by_file: dict = {}
            for c in candidates:
                by_file.setdefault(c.get("metadata", {}).get("filename"), []).append(c)
            # One file at a time: rerank() drops passages with the same text,
            # so of two versions of a document only one was ever named.
            scores = {}
            for filename, own in by_file.items():
                ranked = _rerank(own, query=question, final_k=1)
                if ranked:
                    scores[filename] = ranked[0].get("reranker_score", ranked[0].get("score", -99.0))
            if not scores:
                return False, None, []
            best = max(scores, key=scores.get)
            enough = max(SUGGESTION_MIN_SCORE, scores[best] - SUGGESTION_SAME_ANSWER_MARGIN)
            also = [f for f, score in scores.items() if f and f != best and score >= enough]
            return scores[best] >= SUGGESTION_MIN_SCORE, best, also
        except Exception:
            return True, None, []   # fail open — keep the prompt if check errors

    def _validate_topics() -> list:
        validated = []
        for topic in clean:
            matches = [(p, *_best_match(p)) for p in topic["prompts"]]
            kept = [(p, filename, also) for p, answerable, filename, also in matches if answerable]
            if kept:
                # "files" and "also" run parallel to "prompts": the UI shows
                # which document each question is about, and offers it under
                # the others that answer it too.
                validated.append({**topic, "prompts": [p for p, _, _ in kept],
                                  "files": [filename for _, filename, _ in kept],
                                  "also": [also for _, _, also in kept]})
        return validated

    return _validate_topics()


def _write_document_questions(file_id: str) -> dict:
    """More questions about one document, none of them already offered."""
    record = store.files.get(file_id)
    if record is None:
        raise _NoQuestions("This document is no longer in the library.")
    chunks = store.get_file_chunks(file_id)
    if not chunks:
        raise _NoQuestions("This document has no readable text yet.")
    signature = _text_signature(file_id)

    general = (_suggestions_cache["result"] or {}).get("topics", [])
    known = [p for t in general + _remembered_topics()
             for p, f in zip(t["prompts"], t.get("files", [])) if f == record["filename"]]

    excerpts = "\n\n".join(
        f"[{c['metadata']['filename']} p{c['metadata'].get('page',1)}]: {c['text'][:400]}"
        for c in _sample_for_suggestions(chunks, total=30)
    )
    prompt = f"{_suggestion_prompt(2)}\n\nDocument excerpts:\n{excerpts}"
    if known:
        prompt += "\n\nAlready offered, so write different ones:\n" + "\n".join(f"- {p}" for p in known)

    written = _clean_topics(_ask_for_topics(prompt), 2)
    seen = {p.strip().lower() for p in known}
    for topic in written:
        topic["prompts"] = [p for p in topic["prompts"] if p.strip().lower() not in seen]
    written = [t for t in written if t["prompts"]]
    if not written:
        raise _NoQuestions("No new questions were found in this document.")

    topics = _answerable_topics(written, file_id)
    if not topics:
        raise _NoQuestions("None of the questions written could be answered from this document.")
    for topic in topics:
        # Searched in this document alone, so it is the one each question is about.
        topic["files"] = [record["filename"]] * len(topic["prompts"])
        topic["also"] = [[] for _ in topic["prompts"]]

    earlier = _document_questions.get(file_id)
    kept = earlier[1] if earlier and earlier[0] == signature else []
    _document_questions[file_id] = (signature, kept + topics)
    return {"topics": topics, "generated": True}


@app.get("/suggestions", tags=["suggestions"])
@limiter.limit("10/minute")
async def get_suggestions(request: Request, file_id: str | None = None) -> dict:
    """
    Topic cards of questions about the uploaded documents, or, with *file_id*,
    new questions about that one. A failure says why in "message".
    """
    # Model calls and reranking block, so everything slow runs in the executor.
    event_loop = asyncio.get_event_loop()

    if file_id:
        try:
            return await event_loop.run_in_executor(None, _write_document_questions, file_id)
        except _NoQuestions as exc:
            return {"topics": [], "generated": False, "message": str(exc)}
        except Exception as exc:
            print(f"  [ERR]  [suggestions] {exc}")
            return {"topics": [], "generated": False, "message": "Something went wrong on the server."}

    if store.is_empty():
        return {"topics": [], "generated": False,
                "message": "Upload documents to get suggestions."}

    def _with_remembered(result: dict) -> dict:
        return {**result, "topics": result["topics"] + _remembered_topics()}

    fingerprint = _suggestions_fingerprint()
    if _suggestions_cache["fingerprint"] == fingerprint and _suggestions_cache["result"] is not None:
        return _with_remembered(_suggestions_cache["result"])

    sample_text = "\n\n".join(
        f"[{c['metadata']['filename']} p{c['metadata'].get('page',1)}]: {c['text'][:400]}"
        for c in _sample_for_suggestions(store.get_all_chunks(), total=30)
    )

    def _general() -> list:
        raw = _ask_for_topics(f"{_suggestion_prompt(4)}\n\nDocument excerpts:\n{sample_text}")
        return _answerable_topics(_clean_topics(raw, 4))

    try:
        result = {"topics": await event_loop.run_in_executor(None, _general), "generated": True}
    except Exception as exc:
        # Not cached, so the next call tries again.
        return _with_remembered({"topics": [], "generated": False, "message": str(exc)})

    _suggestions_cache["fingerprint"] = fingerprint
    _suggestions_cache["result"] = result
    return _with_remembered(result)

# ── System endpoints ──────────────────────────────────────────────────────────

@app.get("/stats", response_model=StatsResponse)
async def stats() -> StatsResponse:
    return StatsResponse(**get_stats())


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        docs_loaded=len(store.files),
        total_chunks=store.total_chunks(),
        model_fast=GROQ_FAST,
        model_strong=GROQ_STRONG,
        model_reasoning=GROQ_QWEN,
    )


def _produced_answer(loop_result: dict) -> bool:
    """
    False when something failed (the AI provider, its settings, or Archiva
    itself): the reply is a fixed message, not an answer. It isn't
    saved to the conversation (the next follow-up would be anchored to it)
    or logged as an answer (it counted against the validator pass rate).
    """
    return loop_result.get("reflection_reason") not in NO_ANSWER_REASONS


def _answer_checks(loop_result: dict, model_id: str, elapsed_ms: int, flagged: bool) -> dict:
    """The verification fields the done frame sends, saved with the turn so a
    reopened conversation shows the same evidence (frontend/src/evidence.js)."""
    return {
        "model_used":        model_id,
        "latency_ms":        elapsed_ms,
        "flagged":           flagged,
        "attempts":          loop_result.get("attempts", 1),
        "reflected":         loop_result.get("reflected", False),
        "reflection_reason": loop_result.get("reflection_reason", "not_reflected"),
        "confidence":        round(loop_result.get("confidence", 1.0), 3),
        "failure_type":      loop_result.get("failure_type"),
    }


@app.get("/conversations")
async def list_conversations(limit: int = 30) -> dict:
    """Recent conversations, newest first (each keeps its last 10 turns)."""
    return {"conversations": memory.list_sessions(max(1, min(limit, 100)))}


@app.get("/conversations/{session_id}")
async def get_conversation(session_id: str) -> dict:
    history = memory.get_history(session_id)
    if not history:
        raise HTTPException(status_code=404, detail="No conversation history found for this session.")
    return {"session_id": session_id, "turns": [e.model_dump() for e in history]}


@app.delete("/conversations/{session_id}")
@limiter.limit("30/minute")
async def delete_conversation(request: Request, session_id: str) -> dict:
    memory.clear(session_id)
    return {"deleted": True, "session_id": session_id}


@app.get("/conversations/{session_id}/export")
async def export_conversation(session_id: str, format: str = "markdown") -> Response:
    history = memory.get_history(session_id)
    if not history:
        raise HTTPException(status_code=404, detail="No conversation history found for this session.")

    if format == "markdown":
        content = to_markdown(session_id, history)
        return Response(
            content=content,
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="conversation_{session_id}.md"'},
        )

    if format == "pdf":
        content = to_pdf(session_id, history)
        return Response(
            content=content,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="conversation_{session_id}.pdf"'},
        )

    raise HTTPException(
        status_code=400,
        detail=f"Unsupported export format '{format}'. Supported: markdown, pdf",
    )


# ── Admin routes ──────────────────────────────────────────────────────────────

@app.get("/admin/documents", tags=["admin"])
async def admin_list_documents():
    rows = db_list_all_documents()
    return {"documents": [dict(r) for r in rows]}


@app.get("/admin/reingestion-queue", tags=["admin"])
async def admin_reingestion_queue(clear: bool = False):
    """
    Return all entries in the healer reingestion signal queue.

    Queueing is operator-driven, not automatic: nothing in the live
    reflection pipeline currently detects "this data is stale" from a
    query/answer/chunks alone (unlike the other failure types, staleness
    needs an external signal reflection doesn't have) — see
    agents/reflection.py's _map_failure_type() docstring. An operator (or
    a future signal source) queues an entry by writing OUTDATED_DATA as
    the failure_reason via agents/healer.py's REINGEST action.
    Pass ?clear=true to flush the queue after reading.
    """
    import json as _json
    from config import REINGESTION_QUEUE_PATH

    queue_path = REINGESTION_QUEUE_PATH
    entries = []
    if os.path.exists(queue_path):
        try:
            with open(queue_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            entries.append(_json.loads(line))
                        except Exception:
                            pass
            if clear:
                open(queue_path, "w").close()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to read queue: {exc}")

    return {
        "count":   len(entries),
        "cleared": clear,
        "entries": entries,
    }


@app.post("/admin/reingestion-queue/process", tags=["admin"])
@limiter.limit("5/minute")
async def admin_process_reingestion_queue(request: Request) -> dict:
    """
    Consume the reingestion signal queue: re-parse + re-chunk every active
    document from its persisted upload (see ingestion/reingest.py), replace
    its chunks in the store, then clear the queue.

    Limitation: this re-runs today's parser/chunker against the ORIGINAL
    uploaded bytes — it refreshes chunking, not the underlying data. If a
    queued entry means the source document itself is out of date, someone
    still needs to upload a newer version; this just makes sure that once
    they do (or once parsing/chunking logic improves), a refresh is one
    call away instead of nothing at all.
    """
    def queued() -> list:
        if not os.path.exists(REINGESTION_QUEUE_PATH):
            return []
        with open(REINGESTION_QUEUE_PATH, "r", encoding="utf-8") as f:
            return [line for line in f if line.strip()]

    async with _library_job:
        entries = len(queued())
        if entries == 0:
            return {"processed_queue_entries": 0, "refreshed": [], "skipped": [],
                    "message": "Queue is empty — nothing to process."}

        # Each file is saved as soon as it is replaced, so the refresh is
        # durable, not just in-memory until the next restart.
        summary = await refresh_all_from_disk(
            store, UPLOADED_DOCS_DIR, executor=_upload_reader,
            embed=precompute_embeddings, save=_save_added_file)

        # Questions are answered meanwhile and may have queued more: keep those.
        later = queued()[entries:]
        with open(REINGESTION_QUEUE_PATH, "w", encoding="utf-8") as f:
            f.writelines(later)

    return {"processed_queue_entries": entries, **summary}



@app.get("/admin/stats", tags=["admin"])
async def admin_stats():
    sql_stats  = db_get_system_stats()
    live_stats = get_stats()
    # Both carry "total_queries": the in-memory one (since this process
    # started) wins the merge, so the all-time count of logged answers, the
    # denominator of success_rate, is also returned under its own name.
    return {**sql_stats, **live_stats,
            "answers_logged": sql_stats["total_queries"],
            "store_chunks": store.total_chunks(),
            "store_files":  len(store.files)}


@app.delete("/admin/documents/{doc_id}", tags=["admin"])
@limiter.limit("20/minute")
async def admin_delete_document(request: Request, doc_id: str):
    doc = db_get_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")

    if not store.delete_file(doc_id):
        store.remove_pending(doc_id)   # cancels an in-flight OCR job
    try:
        delete_file_from_postgres(doc_id)
    except Exception as exc:
        print(f"[WARN] Failed to persist deletion of {doc_id!r}: {exc}")

    return {"deleted": True, "doc_id": doc_id}


@app.delete("/admin/bulk-delete/documents", tags=["admin"])
@limiter.limit("5/minute")
async def admin_delete_all_documents(request: Request):
    """Alias for DELETE /documents/clear-all — prefer that endpoint."""
    return await clear_all_documents(request)


@app.delete("/documents/clear-all", tags=["documents"])
@limiter.limit("5/minute")
async def clear_all_documents(request: Request):
    """Delete ALL documents from the store."""
    global _times_cleared
    loop = asyncio.get_running_loop()

    # Documents in Postgres that aren't in memory (e.g. after a failed sync) go
    # too. Listed first: afterwards the list could hold a file added since.
    in_postgres = [d["id"] for d in await loop.run_in_executor(None, db_list_all_documents)
                   if not d["is_deleted"]]

    # In memory now, in Postgres a moment later: a reload in between would
    # bring everything back.
    with synchronizer.write_guard():
        file_ids = set(in_postgres) | set(store.files) | set(store.pending)
        _times_cleared += 1
        store.pending.clear()   # also cancels any in-flight OCR jobs
        store.files.clear()
        store.chunks.clear()
        store.file_hash_map.clear()
        store._chunk_hashes.clear()
        store._rebuild_index()

        if file_ids:
            try:
                await loop.run_in_executor(None, delete_files_from_postgres, list(file_ids))
            except Exception as exc:
                print(f"[WARN] Failed to persist clearing the library: {exc}")

    # Only documents that were live: the full row list also holds every
    # document removed earlier, which used to inflate this number.
    return {
        "deleted": True,
        "count": len(file_ids),
        "message": f"Cleared all documents and chunks. Ready for fresh document ingestion!"
    }

