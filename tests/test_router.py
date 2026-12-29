"""Tests for agents/router.py — deterministic fast/strong model routing
(no LLM, no Qwen; RULE 21). Scores are the reranker's."""

from config import GROQ_FAST, GROQ_STRONG, ROUTER_FAST_MIN_SCORE
from agents.router import route


def test_complex_keyword_routes_to_strong_regardless_of_score():
    assert route("please compare these two documents", top_score=10.0) == GROQ_STRONG


def test_long_query_routes_to_strong_regardless_of_score():
    query = " ".join(["word"] * 25)  # > ROUTER_LONG_QUERY (20) words
    assert route(query, top_score=10.0) == GROQ_STRONG


def test_low_score_routes_to_strong():
    assert route("what is the notice period", top_score=ROUTER_FAST_MIN_SCORE - 0.1) == GROQ_STRONG


def test_high_score_short_simple_query_routes_to_fast():
    assert route("what is the notice period", top_score=5.0) == GROQ_FAST


def test_score_exactly_at_threshold_routes_to_fast():
    assert route("what is the notice period", top_score=ROUTER_FAST_MIN_SCORE) == GROQ_FAST
