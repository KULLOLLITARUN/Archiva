from config import COMPLEX_KEYWORDS, GROQ_FAST, GROQ_STRONG, ROUTER_FAST_MIN_SCORE, ROUTER_LONG_QUERY


def route(query: str, top_score: float) -> str:
    """
    Deterministic router — NO LLM, NO Qwen. (RULE 21)
    Returns the model ID to use for this request.

    top_score is the best reranker (cross-encoder) score of the passages found:
      below ROUTER_FAST_MIN_SCORE  weak match  -> strong model
      at or above it               good match  -> fast model is enough

    It must be the reranker's score. The fused search score never exceeds
    about 0.03, so comparing that one sent every question to the strong model.
    Groq limits each model separately (100 requests a day on the free plan),
    so the strong model ran out while the fast one was never used.
    """
    q = query.lower()

    if any(kw in q for kw in COMPLEX_KEYWORDS):
        return GROQ_STRONG

    if len(query.split()) > ROUTER_LONG_QUERY:
        return GROQ_STRONG

    if top_score < ROUTER_FAST_MIN_SCORE:
        return GROQ_STRONG

    return GROQ_FAST
