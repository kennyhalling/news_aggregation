"""
Turns raw feed articles into a ranked list of STORIES.

  1. Group: articles that dedupe.py put in the same story become ONE feed entry.
  2. Hide: a story is hidden if you thumbs-downed any article in it.
  3. Rank: newer is better, plus a bonus for words/sources/topics you have liked and a
     penalty for ones you have disliked. No extra libraries, no model: just counting.

Everything here is a pure function (no database), so it is easy to test.
"""
import re
from collections import Counter
from datetime import datetime

STOPWORDS = frozenset("""
a an the and or but of to in on at for with from by as is are was were be been it its this that
these those after before over under into about says say said new more than not will can has have
had how why what who when where which their they them his her you your our we us up out off
""".split())

AFFINITY_WEIGHT = 0.6   # how much feedback can move a story, compared with 1.0 for recency
SOURCES_BONUS = 0.05    # tiny bonus per extra outlet covering the story (capped at 3 outlets)


def tokens(article: dict) -> set[str]:
    """Words of the headline, plus the source and topic names tagged so they can't collide."""
    words = {w for w in re.findall(r"[a-z0-9]+", (article.get("headline") or "").lower())
             if len(w) >= 3 and w not in STOPWORDS}
    out = set(words)
    if article.get("source"):
        out.add("src:" + article["source"].lower())
    for t in article.get("topics") or []:
        out.add("topic:" + t.lower())
    return out


def build_profile(feedback_articles: list[dict]) -> dict[str, float]:
    """
    feedback_articles: articles with a `feedback` of True or False.
    Returns token -> weight in (-1, 1). A token seen only in liked articles tends toward +1,
    only in disliked toward -1. The +1 in the denominator keeps a single vote from being extreme.
    """
    liked, disliked = Counter(), Counter()
    for a in feedback_articles:
        if a.get("feedback") is True:
            liked.update(tokens(a))
        elif a.get("feedback") is False:
            disliked.update(tokens(a))
    return {tok: (liked[tok] - disliked[tok]) / (liked[tok] + disliked[tok] + 1)
            for tok in set(liked) | set(disliked)}


def affinity(article: dict, profile: dict[str, float]) -> float:
    """Average weight of the article's tokens that the profile knows. 0 when it knows none."""
    known = [profile[t] for t in tokens(article) if t in profile]
    return sum(known) / len(known) if known else 0.0


def _group_key(a: dict) -> int:
    # Articles with no story row (e.g. placeholder headlines) stand alone.
    return a["story_id"] if a.get("story_id") is not None else -a["id"]


def rank_stories(articles: list[dict], profile: dict[str, float], now: datetime,
                 window_days: float, limit: int, include_rejected: bool = False) -> list[dict]:
    groups: dict[int, list[dict]] = {}
    for a in articles:
        groups.setdefault(_group_key(a), []).append(a)

    scored = []
    for members in groups.values():
        if not include_rejected and any(m["feedback"] is False for m in members):
            continue
        # The article we show: prefer one that has a summary, then the earliest published.
        members.sort(key=lambda m: (not m.get("summary"), m["published"]))
        lead, others = members[0], members[1:]

        newest = max(m["published"] for m in members)
        age_days = max((now - newest).total_seconds() / 86400, 0)
        recency = max(0.0, 1.0 - age_days / max(window_days, 1))
        score = (recency
                 + AFFINITY_WEIGHT * max(affinity(m, profile) for m in members)
                 + SOURCES_BONUS * min(len(members) - 1, 2))

        story = dict(lead)
        story["also_reported_by"] = [
            {"source": o["source"], "url": o["url"], "headline": o["headline"]} for o in others]
        story["_score"] = score
        scored.append(story)

    scored.sort(key=lambda s: (s["_score"], s["published"]), reverse=True)
    out = scored[:limit]
    for s in out:
        s.pop("_score", None)
    return out
