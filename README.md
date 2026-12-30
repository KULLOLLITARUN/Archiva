# Archiva — Self-Healing Agentic RAG for Your Documents

A self-hosted document Q&A system built with FastAPI + React. Answers questions
**strictly from your loaded documents** — hybrid retrieval, cross-encoder
reranking, and a self-healing reflection loop that retries and repairs its own
failures before ever returning an answer.

> **Open / no-auth edition.** Every endpoint is unauthenticated by design —
> this runs as a self-hosted, single-instance tool, not a multi-tenant
> service. See [Known Limitations](#known-limitations-deliberate-not-oversights)
> before deploying it anywhere other endpoints can reach.

CI: 1,047 backend tests (Python 3.10 and 3.12, with a real Postgres service)
and 222 frontend tests run on every push to `main` and every pull request via
`.github/workflows/tests.yml`. No Groq API key is required: every LLM call in
the suite is mocked.

---

## Architecture at a Glance

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture-dark.png">
  <img alt="How a question becomes a checked answer: the browser sends it to FastAPI, it is normalized and checked for safety, split if it has several steps, looked up in the cache, searched for, reranked and sent to a Groq model. Reflection then checks the draft: a failed draft is retried, a passed one goes through the output validator and back to the user." src="docs/architecture-light.png">
</picture>

There is also an interactive version, where every box links to the code behind
it: download [docs/architecture.html](docs/architecture.html) and open it in a
browser (GitHub only shows its source).

1. **Prepare.** The question is normalized, a follow-up is rewritten using the conversation, and the safety layer checks it: patterns first, then an ambiguity count, and an LLM classifier only for ambiguous input.
2. **Split.** A multi-step question becomes sub-questions. Each goes through the steps below, and the answers are merged. See [Multi-Hop Questions](#multi-hop-questions).
3. **Cache.** A near-identical earlier question (cosine ≥ 0.97 and the same key words) returns its saved answer without searching or answering again.
4. **Search.** BM25 and dense vectors each return 20 candidates, reciprocal rank fusion merges them, and a cross-encoder reranks the top 20 down to 5. For a comparison, BM25 takes the best passages of each file instead.
5. **Build the context.** Each passage brings its parent section. Passages that look like prompt injection are screened out, near-duplicates are dropped (MMR), and long ones are shortened.
6. **Ask.** Complex or long questions and weak matches go to the strong model, the rest to the fast one. If the chosen model is out of requests, the other one answers.
7. **Check.** Reflection tests the draft without an LLM: word overlap with the sources, numbers that aren't in them, contradictions. A borderline first answer also goes to an LLM judge.
8. **Heal and retry.** A failed draft is retried, up to `MAX_REFLECTION_ATTEMPTS` in total, for example with a rewritten query, a stricter prompt or the strong model.
9. **Validate.** The output validator flags figures it can't find in the sources, and the answer is returned with those sources.

**"Not found" and "No answer" are different.** "Not found in the document" means
nothing in the documents was found to answer the question, or the answer was
withheld because even the strong model gave figures the sources don't support.
When the AI service is down, out of requests, or rejects the
API key, the app shows "No answer" with the reason.

One healing action, `REINGEST`, is never triggered automatically: a
question, its answer and its passages can't show that a document is out of date.
It needs `OUTDATED_DATA` as the failure reason; see `_map_failure_type()` in
`agents/reflection.py`.

---

## Quick Start

> **Setting this up on a new machine?** See [docs/SETUP.md](docs/SETUP.md) for a full
> step-by-step walkthrough — including creating the Postgres role/database
> and troubleshooting (forgotten password, port conflicts, etc.). The
> summary below assumes Postgres and `.env` are already in place.

### 1. Prerequisites

- Python 3.10+
- Node.js 18+
- A Groq API key → https://console.groq.com
- A local Postgres instance (document/chunk/feedback persistence — see
  [Database Setup](#database-setup) below)

### 2. Configure

```bash
cp .env.example .env
# GROQ_API_KEY and DATABASE_URL are both required; everything else has a
# sane default.
```

### 3. Install & Run

**Windows:**
```bat
.\start.bat
```

**Linux / macOS:**
```bash
bash start.sh
```

This installs dependencies, starts the FastAPI backend on port 8000, and the
React frontend on http://localhost:3000.

### 4. Add Documents

Either use the `/upload` endpoint (from the UI, or directly — see below), or
drop files into `test_docs/` and call `POST /reload`.

Uploads are read one at a time, on a separate thread, so questions are still
answered while a long PDF is being read. `POST /reload`, re-reading stored files
and clearing the library don't hold up the app either.

---

## Manual Setup (Step by Step)

```bash
# Install Python dependencies (includes pytest)
pip install -r requirements.txt

# Start backend
uvicorn main:app --reload
# → http://localhost:8000

# Start frontend (new terminal)
cd frontend
npm install
npm run dev
```

---

## Database Setup

Archiva persists documents, chunks (+ embeddings), and feedback logs in
Postgres — no SQLite, no pickle file.

**Quickest:** `docker compose up -d` runs Postgres 16 with the role and
database below already created, plus an `archiva_test` database for the
Postgres tests. The connection strings are in the comment at the top of
`docker-compose.yml`.

**Native install:** use a dedicated role/database, not your Postgres
superuser:

```sql
CREATE ROLE archiva LOGIN PASSWORD 'choose_a_password';
CREATE DATABASE archiva OWNER archiva;
-- Optional: lets the Postgres tests run locally (they TRUNCATE, so they
-- only accept a database named *_test). Run as the superuser.
CREATE DATABASE archiva_test OWNER archiva;
```

Then set `DATABASE_URL` in `.env`:

```
DATABASE_URL=postgresql://archiva:choose_a_password@localhost:5432/archiva
```

That's it — `db/postgres.py`'s schema (`db/schema.sql`) is applied
automatically and idempotently every time the app starts (`init_db()` in
`main.py`'s lifespan, and at the top of `load_docs.py`). No separate
migration step, no manual `psql -f schema.sql` required, on this machine
or a fresh clone.

No pgvector, and that's deliberate, not a gap: embeddings are stored as a
plain array column and similarity search stays application-side
brute-force cosine — see `db/schema.sql`'s module docstring for the full
reasoning and the exact condition for revisiting it.

---

## Project Structure

```
rag_agentic/
│
├── main.py               ← FastAPI app: all HTTP endpoints
├── config.py              ← All settings, thresholds, and constants
│
├── db/                     ← Postgres persistence
│   ├── postgres.py            connection + schema application + data-access
│   ├── schema.sql              documents / chunks / sessions / version / OCR-lease tables
│   └── store_sync.py            loads/persists MultiDocStore; keeps workers in sync
│
├── agents/                ← The reasoning layer
│   ├── loop.py               orchestrates retrieve→generate→reflect→heal
│   ├── decomposer.py          multi-hop query splitting
│   ├── reflection.py          deterministic answer-quality checks
│   ├── root_cause.py          failure_type → healing action mapping
│   ├── healer.py               applies the healing action
│   ├── judge.py                 optional LLM faithfulness check
│   ├── context_optimizer.py    MMR, compression, citations, injection screening
│   ├── router.py                picks fast vs strong model
│   ├── safety.py                 query-level prompt-injection screening
│   ├── worker.py                  Groq call + prompt construction
│   ├── query_rewriter.py           LLM-assisted retry query rewriting
│   ├── validator.py, state.py
│
├── retrieval/              ← Hybrid search
│   ├── store.py               in-memory chunk store + BM25 index
│   ├── search.py               BM25, RRF fusion, hybrid_retrieve()
│   ├── dense.py                 sentence-transformer embeddings + cache
│   └── reranker.py               cross-encoder reranking
│
├── ingestion/               ← Parsing and chunking
│   ├── parser.py               .txt/.pdf/.docx/.md/.csv/.html
│   ├── ocr.py                   OCR of scanned PDFs (RapidOCR)
│   ├── ocr_jobs.py               background OCR jobs: lifecycle, leases, recovery
│   ├── docling_jobs.py           optional second, detailed reading of PDFs, in the background
│   ├── docling_reader.py         the program that does it, run with Docling's own Python
│   ├── pdf_page.py               a PDF page as a picture, and where a cited passage is on it
│   ├── chunker.py               parent-child chunking, log-aware chunking
│   └── reingest.py               persisted-file reprocessing (REINGEST action)
│
├── cache/
│   └── semantic_cache.py     cosine-similarity query cache
│
├── chatbot/                ← Session-level query handling
│   ├── memory.py (Postgres-backed sessions), normalizer.py, rewriter.py, intent.py
│
├── llm/
│   └── groq_manager.py       multi-key rotation, rate-limit handling
│
├── monitor/                ← Observability
│   ├── logger.py, feedback.py
│
├── models/
│   └── schemas.py            Pydantic request/response models
│
├── eval/                   ← Offline quality regression harnesses
│   ├── run_eval.py             retrieval quality (no API key)
│   ├── run_public_eval.py      does the right section reach the AI? 68 questions
│   │                           on long public documents (no API key)
│   ├── run_answer_eval.py      end-to-end answer quality (live Groq calls)
│   ├── golden_queries.json, answer_baseline.json, fixtures/
│   ├── public_cases.json, public_baseline.json, public_docs/
│
├── tests/                  ← 1,047 tests, unit + HTTP integration + Postgres
├── .github/workflows/       ← CI (runs a Postgres service too)
│
├── docs/                    ← setup guide, architecture diagram
│
└── frontend/                ← React + Vite UI, with its own 222 tests
```

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST   | `/chat` | Send a message, get an answer (full self-healing pipeline) |
| POST   | `/chat/stream` | Same, streamed via SSE |
| POST   | `/upload` | Upload a document (`.txt/.pdf/.docx/.md/.csv/.html`) |
| DELETE | `/files/{file_id}` | Remove a file and its chunks |
| GET    | `/files/{file_id}/pages/{number}` | A page of an uploaded PDF, as a PNG |
| POST   | `/files/{file_id}/pages/{number}/marks` | Where a cited passage's marked words are on that page |
| GET    | `/docs-loaded` | List loaded files + chunk counts + opening text (`ocr: true` for scans; `reread` for a [detailed reading](#detailed-reading-of-pdfs-docling)) |
| POST   | `/reload` | Re-index everything in `test_docs/` |
| GET    | `/suggestions` | LLM-generated questions from loaded documents, with the file each is about |
| GET    | `/stats` | Pipeline stats (model usage, latency, failure types) |
| GET    | `/health` | System status + configured models |
| GET    | `/conversations` | Recent conversations, newest first (each keeps its last 10 turns) |
| GET    | `/conversations/{session_id}` | One conversation's turns, with each answer's saved checks |
| DELETE | `/conversations/{session_id}` | Delete a conversation |
| GET    | `/conversations/{session_id}/export` | Export as Markdown or PDF (`?format=pdf`) |
| GET    | `/admin/documents` | List all documents (including soft-deleted) |
| GET    | `/admin/reingestion-queue` | View the healer's REINGEST signal queue |
| POST   | `/admin/reingestion-queue/process` | Reprocess queued documents from persisted uploads, then clear the queue |
| GET    | `/admin/stats` | Combined SQL + live pipeline stats |
| DELETE | `/admin/documents/{doc_id}` | Admin document delete |
| DELETE | `/documents/clear-all` | Delete **all** documents and chunks |
| DELETE | `/admin/bulk-delete/documents` | Same as `/documents/clear-all`; prefer that one |

### Example `/chat` request

```bash
curl -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"session_id": "test-123", "message": "What is the termination clause?"}'
```

### Example response

```json
{
  "answer": "Either party may terminate with 30 days written notice... [Source: sample_contract.txt | Page 1]",
  "sources": [
    {
      "filename": "sample_contract.txt",
      "page": 1,
      "text": "Either party may terminate this Agreement...",
      "score": 0.0164
    }
  ],
  "intent": "qa",
  "model_used": "openai/gpt-oss-120b",
  "latency_ms": 890,
  "flagged": false,
  "attempts": 1,
  "reflected": false,
  "confidence": 0.94
}
```

> **Note:** `score` is the fused RRF score from hybrid retrieval (small
> floats, ~0.005–0.05), not a bounded 0–1 similarity.

---

## Configuration

Edit `.env` to tune behaviour — see `config.py` for the full list with inline
explanations. The most commonly tuned:

| Variable | Default | Description |
|----------|---------|-------------|
| `FINAL_K` | 5 | Chunks sent to the LLM after reranking |
| `MAX_REFLECTION_ATTEMPTS` | 3 | Max retrieve→generate→reflect cycles per query |
| `MIN_REFLECTION_CONFIDENCE` | 0.4 | Confidence floor to accept an answer without retry |
| `SEMANTIC_CACHE_THRESHOLD` | 0.97 | Minimum cosine similarity for a query cache hit. The key words must also match, in order: similarity alone can't tell "invoice 1042" from "invoice 1043" |
| `MAX_UPLOAD_BYTES` | 52428800 (50 MB) | Larger uploads are refused |
| `MAX_TOTAL_CHUNKS` | 5000 | Hard cap on total stored chunks (see Known Limitations) |
| `OCR_ENABLED` | true | Turn background OCR of scanned PDFs on/off |
| `OCR_MAX_PAGES` | 50 | Pages OCR'd per file (beyond this, the rest is skipped) |
| `OCR_MIN_LINE_CONFIDENCE` | 0.6 | OCR lines below this confidence are dropped, not indexed |
| `DOCLING_DIR` | empty (off) | Folder made by `setup_docling.py`; turns on the detailed reading of PDFs |
| `DOCLING_MAX_PAGES` | 200 | Pages read in detail per file; later pages keep the quick reading |
| `DOCLING_STALL_SECONDS` | 300 | Docling is stopped if no page finishes for this long |
| `STORE_SYNC_INTERVAL_S` | 2 | How often each worker checks Postgres for document changes made by other workers |
| `ALLOWED_ORIGINS` | ports 3000 and 8000 on `localhost` and `127.0.0.1` | Web pages that may use the API, comma-separated; others are refused |
| `RATE_LIMIT_STORAGE_URI` | `memory://` | Rate-limit counter backend; use `redis://…` for one limit shared by all workers |

---

## Testing

```bash
pip install -r requirements.txt   # includes pytest
pytest -v                          # 1,047 tests, no API key needed
(cd frontend && npm test)          # 222 frontend tests
python eval/run_eval.py            # retrieval-quality report (BM25 + hybrid/dense)
python eval/run_public_eval.py     # harder: 68 questions on long public documents
```

Run `run_public_eval.py` before and after any change to search, chunking or
models. It uses the app's own retrieval code without calling the AI, takes about
a minute and a half, and lists which questions were gained or lost compared with
`eval/public_baseline.json`.

### Answer-quality eval (live)

```bash
PYTHONIOENCODING=utf-8 python eval/run_answer_eval.py
```

Runs every case in the answer suite through the full pipeline against the
real Groq API and compares the result with `eval/answer_baseline.json`
(pass rate, tokens and latency per case, newly failing / passing cases).
Add `--store public --cases eval/public_cases.json` to grade answers to the
harder questions; that is 73 cases, most of a day's free Groq requests.
It needs `GROQ_API_KEY`, so CI doesn't run it. It takes 10-15 minutes on
Groq's free tier (8000 tokens/min); short rate-limit waits are absorbed by
the worker's retry. `--only` / `--case` run a subset, and
`--save-baseline` refuses to save a run that was partial or hit provider
errors.

`tests/` covers the deterministic core (reflection, healing, chunking, fusion,
caching, decomposition) as unit tests, plus HTTP-layer integration tests
against the real FastAPI app (`tests/test_api_integration.py`) and direct
Postgres integration tests (`tests/test_postgres.py`). None of it needs a
live Groq call — the suite mocks every LLM boundary.

The Postgres-dependent tests (`test_postgres.py`, `test_api_integration.py`,
`test_api_ocr.py`, `test_api_docling.py`, `test_coordination_db.py`,
`test_upload_background.py`, `test_library_jobs_background.py`) skip automatically — not fail —
when `DATABASE_URL` isn't reachable, so the rest of the suite still runs fine
without a database up. CI runs a real Postgres service, so nothing is
permanently skipped there.

**These tests `TRUNCATE` every table they touch**, so they refuse to run
against a database that looks like it holds real data: `DATABASE_URL` must
name a database ending in `_test`, be pinned to an isolated schema
(`?options=-csearch_path%3Dmy_test_schema`), or you must set
`ARCHIVA_ALLOW_DESTRUCTIVE_TESTS=1` (CI does, since its Postgres is a
throwaway container). Otherwise they skip with a message saying why.

---

## Models Used

| Role | Config Variable | Default | Provider |
|------|------------------|---------|----------|
| Fast worker (simple queries, query rewriting, decomposition, faithfulness judge) | `GROQ_FAST` | `openai/gpt-oss-20b` | Groq |
| Strong worker (complex queries, healing escalation) | `GROQ_STRONG` | `openai/gpt-oss-120b` | Groq |
| Safety classifier / suggestions | `GROQ_QWEN` | `qwen/qwen3.8-27b` | Groq |
| Dense embeddings | `DENSE_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Local |
| Cross-encoder reranker | `CROSS_ENCODER_MODEL` | `cross-encoder/ms-marco-MiniLM-L-6-v2` | Local |
| Keyword retrieval | — | BM25 (`rank-bm25`) | Local / offline |

Any chat model on your Groq plan works: reasoning models (gpt-oss, Qwen3)
get the request parameters they need automatically (see
`light_completion_params()` in `llm/groq_manager.py`). Groq retires models
from time to time; if requests fail with `model_not_found`, pick current
ones from https://console.groq.com/docs/models and set them in `.env`.

---

## Scanned PDFs (OCR)

A PDF with no extractable text is treated as a scan. `/upload` answers
immediately with `status: "processing"` and the document appears in the
Documents panel with live page progress (`OCR in progress · page 3/10`); it
becomes searchable when OCR finishes. It is not counted or retrievable
before then, and a failure (nothing readable, store full) is shown with its
reason instead of disappearing.

- **Engine:** [RapidOCR](https://github.com/RapidAI/RapidOCR) (ONNX, models bundled) + `pypdfium2` to render pages — both pip-installable, no system binary. If they are missing, scanned uploads fail with an explicit message, as before.
- **Quality policy:** lines below `OCR_MIN_LINE_CONFIDENCE` are dropped, not indexed.
- **Durable:** the raw upload is saved first and the job state lives in Postgres. If the server dies mid-OCR, a worker takes the job over once its lease (`OCR_LEASE_SECONDS`) lapses — it restarts from page 1, it does not resume mid-document.
- **Cancel:** deleting a processing document stops its job at the next page boundary, even if the job is running in a different worker.
- **Retry:** re-uploading a failed scan replaces the failed record.

---

## Detailed Reading of PDFs (Docling)

Optional, and off by default. The quick parser makes a PDF searchable within
moments but misses some tables and breaks the rows of others. With
[Docling](https://github.com/docling-project/docling) set up, each uploaded PDF
is then read a second time in the background, and its passages are replaced
when that is done. It can be asked about the whole time.

```bash
python setup_docling.py D:/archiva-docling   # any folder outside the project, about 2.5 GB
# then add the line it prints to .env and restart the backend:
# DOCLING_DIR=D:/archiva-docling
```

- **Tables stay on their page:** each table is written with its column names once and stored together with the text around it. On 30 new questions about the tables of a 62-page guide, the right row reached the AI for 29, against 27 with the quick reading. When tables were stored on their own it was only 18.
- **Its own environment:** Docling needs a newer `httpx` than the pinned `groq` client can work with, so it runs as a separate program with its own Python. It is not given the API keys or the database password, and it is told to use the models on disk rather than the network.
- **Nothing gets lost:** a page where Docling has less than 90% of the quick reading's characters keeps both readings, and so do the tables of a page where Docling found fewer. If Docling fails, the quick reading stays, and the library says so.
- **Cost:** about 5 seconds a page on a laptop without a graphics card: a 62-page guide took 5 minutes, most of it on pages of large tables. It uses up to 2.4 GB of memory meanwhile, runs at low priority, and does one file at a time.
- **Durable:** like OCR, a job is owned through a lease in Postgres and starts again after a restart. Deleting the document stops it.
- **Which files:** PDFs uploaded while it is on. Scans go through OCR instead, and Word files came out the same either way. To have an older PDF read in detail, remove it and upload it again.

---

## Opening the Real PDF Page

"Open the PDF page" beside a cited passage shows the page of the original file,
scrolled to the words the answer shares with the passage.

- **Nothing is stored for it.** The page is drawn, and the words are looked up in it, when it is opened (`ingestion/pdf_page.py`). It works for every PDF whose upload was kept, with or without Docling. Files added from `test_docs/` have no kept copy.
- **Only certain places are marked.** A figure that stands on the page several times is marked only where the words around it, or its table row, say which one is meant. There can be fewer marks than in the passage, and the page says so when there are none.
- **Scans** open too, without marks: the positions OCR finds are not saved.
- **Older answers**, saved before this existed, don't record which document they came from, so they have no link.
- **Access:** like everything else here it needs no login, so anyone who can reach the server can see the pages of the PDFs in the library. A removed document can no longer be opened.

---

## Multi-Hop Questions

`agents/decomposer.py` splits a question into sub-questions. When a later
step needs an earlier step's *answer*, the decomposer marks it with a `{N}`
placeholder:

> "Which vendor supplies Project Atlas, when does **that vendor's** contract renew, and is **it** before the audit?"
> → `Which vendor supplies Project Atlas?` → `What is the renewal date of {1}?` → `Is {2} before the audit date?`

Steps run in order. Each dependent step is first rewritten into a standalone
question from the real earlier answers (one small fast-model call, with a
mechanical fallback if it fails), then goes through the normal
retrieve→generate→reflect loop. If a step can't be answered, every step that
depends on it is **skipped with an explicit reason** rather than retrieving
for a question that still has an unresolved reference. Independent
sub-questions are unaffected.

A later step can also point at something an earlier step only **names** ("What
is the late fee for Northwind, and who is **its** account manager?"). That step
doesn't depend on the earlier answer: it runs linked to the earlier question,
plus its answer if there is one.

---

## Running multiple workers

```bash
uvicorn main:app --host 127.0.0.1 --port 8000 --workers 4
```

`127.0.0.1` keeps the backend on this computer. With `--host 0.0.0.0`, every
device on the network can read and delete documents, because there is no login.

Every worker keeps its own in-memory store for fast retrieval. What keeps
them consistent:

| State | How it is shared |
|---|---|
| Documents / chunks / embeddings | Every change bumps `store_version` in Postgres in the same transaction. Each worker checks that one number every `STORE_SYNC_INTERVAL_S` seconds and reloads only when it changed, so an upload on worker A is searchable on worker B within a couple of seconds. |
| Chat history | `chat_sessions` table (was `sessions.json`, which workers overwrote each other's turns in). An existing `sessions.json` is imported once and renamed `sessions.json.migrated`. |
| OCR jobs | A lease row per job: one owner at a time, renewed every page, taken over if it lapses. |
| Semantic cache | Cleared whenever the document set changes, locally or from another worker. |

**Not shared** (known, by design): rate-limit counters are per-worker unless
`RATE_LIMIT_STORAGE_URI` points at Redis, so the effective limit is N× the
stated one; and the live counters behind `/stats` are per-worker, so that
endpoint reflects only the worker that served the request (totals from
Postgres in `/admin/stats` are global). Workers must run on one host, or at
least share the `uploaded_docs/` directory.

---

## Known Limitations (Deliberate, Not Oversights)

| Limitation | Why | Revisit when |
|---|---|---|
| Dense retrieval is exact brute-force cosine, no ANN index (pgvector or otherwise) | Sub-millisecond at the current chunk cap; avoids graph tuning/tombstoning and a new native dependency (pgvector has no official Windows binary — see `db/schema.sql`) | `MAX_TOTAL_CHUNKS` is raised well past its current default (tens of thousands of chunks) |
| OCR covers scanned **PDFs** only (not standalone images), capped at `OCR_MAX_PAGES` pages, and low-confidence lines are dropped rather than indexed | Dropping beats indexing noise: garbled text that BM25/dense search happily retrieves invites hallucination. Standalone image upload wasn't needed yet | Image files become an input source, or scans need better accuracy (swap the engine in `ingestion/ocr.py`; it is one function) |
| Each worker holds its own full in-memory copy of the store; workers must share one host (or at least the `uploaded_docs/` directory) and one Postgres | In-memory retrieval stays sub-millisecond; workers stay consistent by polling a Postgres version counter (see [Running multiple workers](#running-multiple-workers)). Memory is multiplied by the worker count | Corpus or worker count makes N copies too expensive, or workers must span hosts — retrieval would then need to query Postgres per request (needs an ANN index) and uploads need shared storage |
| No auth on any endpoint, including destructive ones (`/documents/clear-all`) | Intentional — this is the "open/no-auth edition," see `main.py`'s module docstring. Two limits make up for some of it: the start scripts listen on this computer only, and requests from web pages not in `ALLOWED_ORIGINS` are refused. Neither replaces a login | Never, unless the deployment model changes (e.g. public-facing) — then auth needs to be designed in, not bolted on |
| Multi-hop chains are capped at 4 steps, and a step can only depend on an *earlier* step's answer | Each hop is a full retrieve→generate→reflect pass, so cost and latency grow per hop, and the Groq token budget is tight | Real questions routinely need longer chains, or steps that depend on several earlier answers at once (would need a proper plan-and-execute graph) |

Tables in PDF/DOCX/CSV are extracted with real structure (not flattened
prose) — see [Tabular data](#tabular-data) below. Tables spanning
thousands of rows still get split at `PARENT_CHUNK_SIZE`, same as any
other large single-blob content (see `MAX_INGEST_CHARS` in config.py).

---

## Tabular Data

Tables in PDF (via `pdfplumber`, or better with [Docling](#detailed-reading-of-pdfs-docling)), DOCX, and CSV are extracted as
structured `column=value` rows — not flattened into prose — and kept as
one retrievable unit (up to `PARENT_CHUNK_SIZE`) instead of being
fragmented across scattered chunks, so a retrieved table brings its
**whole** row set into the LLM's context, not just whichever row happened
to match the search query.

The hallucination-grounding check (`agents/reflection.py`) has a narrow,
bounded exception for this: a number in the answer that doesn't appear
verbatim in the source is still accepted if it exactly equals the sum of
a small set of numbers that DO appear (e.g. summing a costs column) —
without this, the system would refuse to answer "what's the total?"
questions even when the underlying arithmetic is fully grounded and
correct. A number with no such explanation is still rejected exactly as
before; this doesn't loosen the check for anything else.

This is retrieval + verified-arithmetic, not a computation engine —
there's no SQL/pandas execution layer. It relies on the LLM performing
the arithmetic itself with the full table in context, which works well
for tables that fit in context but won't scale to a table with thousands
of rows the model can't reason over directly.

---

## Roadmap

- [x] Hybrid retrieval — BM25 + dense embeddings + reciprocal rank fusion
- [x] Cross-encoder reranking, MMR diversification, parent-child chunking
- [x] Self-healing reflection loop with structured failure classification
- [x] Multi-hop query decomposition (independent + simple reference-anchored)
- [x] Semantic query cache
- [x] Document-content prompt-injection screening
- [x] `.txt/.pdf/.docx/.md/.csv/.html` ingestion
- [x] Structured/tabular extraction + retrieval, with verified-arithmetic grounding
- [x] Retrieval-quality eval harness + CI
- [x] Postgres persistence (documents, chunks + embeddings, feedback logs) — replaces SQLite + pickle
- [ ] ANN index (pgvector or otherwise) once chunk-count scale actually needs it
- [x] OCR for scanned PDFs, as a background job (RapidOCR; restart- and crash-safe)
- [x] Detailed second reading of PDFs with Docling, as an optional background job
- [ ] Optional auth layer for non-local deployments
- [x] Sequential multi-hop reasoning — dependent steps resolved from real earlier answers, failed prerequisites skip their dependents
- [x] Multi-process operation — version-synced in-memory stores, Postgres-backed chat sessions, leased OCR jobs
- [ ] Multi-host scaling (shared upload storage, shared rate-limit backend, aggregated live stats)
