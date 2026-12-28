"""
agents/judge.py — Lightweight LLM faithfulness judge.

Called as an optional second-pass check in loop.py when the heuristic
reflection passes but confidence is still below MEDIUM_CONFIDENCE_THRESHOLD.

Design principles:
  - Asks a different model from the one that wrote the answer, with a strict
    yes/no prompt.
  - Shows it exactly what that model read, and the whole answer. Checking
    against an extract means judging support the judge was never shown.
  - Max 20 output tokens — we only need "YES" or "NO".
  - Returns a simple dict: {"faithful": bool, "reason": str}.
  - Never raises — any failure returns {"faithful": True, ...} so the loop
    proceeds rather than blocking on a judge error.
  - Zero side effects: pure function on (query, answer, context).
"""

from typing import Dict

from config import GROQ_FAST, GROQ_STRONG
from llm.groq_manager import groq_manager, light_completion

# ── Configuration ─────────────────────────────────────────────────────────────

_MAX_TOKENS: int     = 20
_TEMPERATURE: float  = 0.0       # fully deterministic

_SYSTEM_PROMPT = (
    "You are a strict factual grounding checker. "
    "Given a CONTEXT extracted from source documents and an ANSWER, "
    "determine if every claim in the ANSWER is directly supported by the CONTEXT.\n"
    "Reply with exactly one word: YES if the answer is fully supported, "
    "NO if any claim lacks grounding.\n"
    "Do not explain. Do not add punctuation. Just YES or NO."
)


# ── Public API ────────────────────────────────────────────────────────────────

def _checker_for(answered_by: str) -> str:
    """
    The model that checks an answer written by *answered_by*.

    A different one. Groq counts tokens per minute for each model, and the
    context sent twice within a minute can pass that limit; the call would fail
    and the answer would be waved through as "judge_error". A model is also a
    poor critic of its own answer.
    """
    return GROQ_STRONG if answered_by == GROQ_FAST else GROQ_FAST


def judge_faithfulness(
    query: str,
    answer: str,
    context: str,
    answered_by: str = "",
) -> Dict:
    """
    Ask the LLM to verify that every claim in *answer* is grounded in *context*.

    Args:
        query:       The user query (for context).
        answer:      The generated answer to check.
        context:     The labelled source text the answer was written from.
        answered_by: Model ID that wrote the answer; another one checks it.

    Returns:
        {
            "faithful": bool,   # True = grounded, False = possible hallucination
            "reason":   str,    # "judge_pass" | "judge_fail" | "judge_error"
        }
    """
    user_message = (
        f"QUESTION: {query}\n\n"
        f"CONTEXT:\n{context}\n\n"
        f"ANSWER:\n{answer}\n\n"
        "Is the ANSWER fully supported by the CONTEXT? Reply YES or NO:"
    )

    try:
        _, client = groq_manager.get_client()
        response = light_completion(
            client, _checker_for(answered_by),
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user",   "content": user_message},
            ],
            temperature=_TEMPERATURE, max_tokens=_MAX_TOKENS,
        )
        raw: str = (response.choices[0].message.content or "").strip().upper()
        if not raw:
            # No verdict at all (e.g. the model ran out of tokens). That is an
            # error, NOT a "NO": reading "" as unfaithful would condemn every
            # answer the judge looked at.
            print("  [WARN]  [judge] empty verdict -- assuming faithful")
            return {"faithful": True, "reason": "judge_error"}
        faithful = raw.startswith("YES")
        reason   = "judge_pass" if faithful else "judge_fail"
        print(f"  [INFO]  [judge] faithfulness={faithful!r} (raw={raw!r})")
        return {"faithful": faithful, "reason": reason}

    except Exception as exc:
        # Never block the loop on a judge error
        print(f"  [WARN]  [judge] LLM judge failed ({exc}) -- assuming faithful")
        return {"faithful": True, "reason": "judge_error"}
