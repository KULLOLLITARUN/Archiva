"""
eval/run_public_eval.py - Does the text that answers a question reach the AI?

run_eval.py asks 5 questions of five half-page samples, and the answer eval
passes 34 of 34 every time, so neither can show whether a change to search
helped. This one asks questions in everyday words about six real documents
(eval/public_docs/, about 1,000 passages, close to a real library).

For each question it runs the app's own retrieve_context() - search, rerank,
section expansion, everything up to the first model call - and checks two things:
  found    the section holding the answer is among the passages search returned
  reached  that section is in the text the AI would read

No AI calls, so it costs none of the daily Groq requests. To grade real
answers to the same questions (one or more requests each):
    python eval/run_answer_eval.py --store public --cases eval/public_cases.json

A case names its evidence: the file, and a pattern found only where the answer
is stated. "unanswerable" cases have none and are for the answer eval only.

Usage:
    python eval/run_public_eval.py                  # run and compare with the baseline
    python eval/run_public_eval.py --save-baseline  # record this run as the baseline
"""

import argparse
import contextlib
import io
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

EVAL_DIR = Path(__file__).parent
DOCS_DIR = EVAL_DIR / "public_docs"
CASES = EVAL_DIR / "public_cases.json"
BASELINE = EVAL_DIR / "public_baseline.json"
DOC_TYPES = (".txt", ".csv")     # README.md there describes the documents, it isn't one


def one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def build_store():
    from ingestion.chunker import chunk_document
    from ingestion.parser import compute_hash, parse_file
    from retrieval.store import MultiDocStore

    store = MultiDocStore()
    for path in sorted(p for p in DOCS_DIR.iterdir() if p.suffix in DOC_TYPES):
        content, file_type = path.read_bytes(), path.suffix[1:]
        chunks = chunk_document(pages=parse_file(content, path.name), file_id=path.stem,
                                filename=path.name, file_type=file_type)
        store.add_file(file_id=path.stem, filename=path.name,
                       content_hash=compute_hash(content), chunks=chunks, file_type=file_type)
    return store


def holds(evidence: dict, sections) -> bool:
    """True if one of *sections* ((filename, text) pairs) states the evidence."""
    return any(name == evidence["file"] and re.search(evidence["text"], one_line(text)) for name, text in sections)


def context_sections(context: str):
    """Split the text the AI reads back into (filename, text) pairs."""
    parts = re.split(r"\[Source: (.+?) \| Page \d+\]\n", context)
    return list(zip(parts[1::2], parts[2::2]))


def run_case(case: dict, store) -> dict:
    from agents.loop import match_strength, retrieve_context
    from agents.router import route
    from chatbot.intent import detect_intent
    from config import CROSS_ENCODER_TOP_N
    from retrieval.search import hybrid_retrieve

    question = case["question"]
    with contextlib.redirect_stdout(io.StringIO()):      # the pipeline logs every step
        candidates = hybrid_retrieve(question, store, top_k=CROSS_ENCODER_TOP_N)
        got = retrieve_context(question, store, detect_intent(question))
    found = [(c["metadata"]["filename"], c["metadata"].get("parent_text") or c["text"]) for c in candidates]
    read = context_sections(got["context"]) if got else []
    score = match_strength(got["top_chunks"] if got else [])
    return {
        "id": case["id"], "category": case["category"],
        "found": all(holds(e, found) for e in case["evidence"]),
        "reached": all(holds(e, read) for e in case["evidence"]),
        "match_strength": round(score, 2), "model": route(question, score),
        "context_words": len(got["context"].split()) if got else 0,
    }


def summarize(records) -> dict:
    by_category = {}
    for r in records:
        row = by_category.setdefault(r["category"], {"reached": 0, "total": 0})
        row["total"] += 1
        row["reached"] += r["reached"]
    return {
        "questions": len(records),
        "found": sum(r["found"] for r in records),
        "reached": sum(r["reached"] for r in records),
        "models": dict(Counter(r["model"] for r in records)),
        "avg_context_words": round(sum(r["context_words"] for r in records) / len(records)),
        "by_category": dict(sorted(by_category.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Does the text that answers a question reach the AI?")
    parser.add_argument("--save-baseline", action="store_true", help="Save this run as the baseline.")
    args = parser.parse_args()

    cases = [c for c in json.loads(CASES.read_text(encoding="utf-8")) if c.get("evidence")]
    store = build_store()
    store.wait_for_embeddings()
    print(f"{store.total_chunks()} passages from {len(store.files)} documents, {len(cases)} questions")

    records = [run_case(c, store) for c in cases]
    summary = summarize(records)
    total = summary["questions"]
    print(f"\n  found by search      {summary['found']}/{total}")
    print(f"  reached the AI       {summary['reached']}/{total}")
    for name, row in summary["by_category"].items():
        print(f"    {name:18s} {row['reached']}/{row['total']}")
    print(f"  model that answers   {summary['models']}")
    print(f"  words sent on average {summary['avg_context_words']}")

    print("\n  Not reached:")
    for r in records:
        if not r["reached"]:
            print(f"    {r['id']:26s} {'found, then dropped by the reranker' if r['found'] else 'not found by search'}")

    if BASELINE.exists():
        before = json.loads(BASELINE.read_text(encoding="utf-8"))
        was = {r["id"]: r["reached"] for r in before["records"]}
        print(f"\n  Baseline: reached {before['summary']['reached']}/{before['summary']['questions']}")
        print(f"    newly reached: {[r['id'] for r in records if r['reached'] and was.get(r['id']) is False] or 'none'}")
        print(f"    newly lost:    {[r['id'] for r in records if not r['reached'] and was.get(r['id'])] or 'none'}")
    if args.save_baseline:
        BASELINE.write_text(json.dumps({"summary": summary, "records": records}, indent=1) + "\n", encoding="utf-8")
        print(f"\n  Baseline saved to {BASELINE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
