"""
"Does my AI setup actually work?" check, used by the setup wizard and the Settings page.

It runs the real analyzer on a small built-in sample article, so a pass proves the whole chain:
the key/model is accepted, the model answers in the JSON format we need, and the analyzer can
parse it. It also times the call so the UI can warn when a local model is too slow.
"""
import time
from datetime import datetime, timezone

import analyzer
from llm import LLMClient, LLMError, OllamaClient
from site_fetching import Article

SAMPLE_TOPICS = [{"id": 1, "name": "Semiconductors"}, {"id": 2, "name": "Gardening"}]

SAMPLE_ARTICLE = Article(
    url="https://example.com/sample",
    headline="Chipmaker breaks ground on new fabrication plant",
    source="example.com",
    published=datetime.now(timezone.utc),
    summary="The company will invest billions to expand production capacity.",
    text_body=(
        "A major chipmaker announced on Tuesday that it has begun construction of a new "
        "fabrication plant intended to produce advanced processors. Executives said the "
        "facility should help ease supply shortages for the computer and automotive industries "
        "once it opens, and that it will employ about three thousand people."
    ),
)

# How many articles one refresh reviews at most (refresh.MAX_AI_ARTICLES). Used for the estimate.
ARTICLES_PER_REFRESH = 40


def check_client(client: LLMClient) -> dict:
    """Run the sample through `client`. Never raises: always returns a dict:
        ok               True if the model gave a usable analysis
        kind             on failure, the LLMError kind (see llm.py), or 'bad_reply'
        message          a sentence for the user
        seconds          time for one analysis (for local models: the second, warmed-up run)
        first_seconds    time for the first call (includes loading a local model)
        estimate_minutes rough time to review a full refresh's worth of articles
        summary          the sample summary the model wrote (so the user can see it work)
    """
    runs = 2 if isinstance(client, OllamaClient) else 1   # first local call loads the model
    timings: list[float] = []
    result = None
    try:
        for _ in range(runs):
            started = time.monotonic()
            result = analyzer.analyze_article(client, SAMPLE_ARTICLE, SAMPLE_TOPICS)
            timings.append(time.monotonic() - started)
            if result is None:
                break
    except LLMError as e:
        return {"ok": False, "kind": e.kind, "message": str(e)}

    if result is None:
        return {"ok": False, "kind": "bad_reply",
                "message": "The model answered, but not in the format this app needs. "
                        "Try a different or larger model."}

    seconds = timings[-1]
    return {
        "ok": True,
        "kind": None,
        "message": "Connected.",
        "seconds": round(seconds, 1),
        "first_seconds": round(timings[0], 1),
        "estimate_minutes": round(seconds * ARTICLES_PER_REFRESH / 60, 1),
        "summary": result.summary,
    }
