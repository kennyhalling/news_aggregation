"""
Groups articles that report the same event into one "story".

The rules, in the order they are applied (see compare() and assign_stories()):
1. Only articles with a real headline are grouped. Headlines guessed from a URL are unreliable.
2. An article joins a story only if it was published within 3 days of the story's first article.
3. A story holds at most one article per source. A source posting a similar headline again (CISA's daily "Adds ... Vulnerabilities to Catalog" posts) is a new event, not a duplicate.
4. If both headlines contain numbers (counts, CVE ids) and the numbers differ, they are different events, however similar the words are.
5. Nearly identical wording joins the story. Moderately similar wording ("maybe") is settled by asking the AI, when one is configured and the per-refresh budget remains. Otherwise it stays separate.
Decisions are saved, so re-running a refresh never regroups or duplicates anything.
"""
import re
import unicodedata
from datetime import timedelta
from typing import Optional

import db
from llm import LLMClient, LLMError

SAME_JACCARD = 0.85     # this share of content words in common: same story
MIN_SUBSET_WORDS = 4    # a headline whose words all appear in another one (4+ words): same story
NEAR_JACCARD = 0.30     # at least this share (and 2+ words in common): ask the AI
WINDOW = timedelta(days=3)
MAX_AI_CALLS = 25       # AI questions per refresh; keeps cost and time bounded

_STOP = set("a an the of in on at to for and or is are was were be by with as from that this "
            "it its says say said new after over into amid about".split())
_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_NUMBER_RE = re.compile(r"cve-\d{4}-\d+|\d[\d,.]*\d|\d")


def normalize(headline: str) -> str:
    s = unicodedata.normalize("NFKD", headline or "").lower()
    s = re.sub(r"\s+[-|–—]\s+[^-|–—]{2,40}$", "", s)    # drop a trailing " - Site Name"
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def tokens(headline: str) -> set[str]:
    return {t for t in normalize(headline).split() if t not in _STOP and len(t) > 1}


def numbers(headline: str) -> set[str]:
    low = (headline or "").lower()
    found = {m.rstrip(".,") for m in _NUMBER_RE.findall(low)}
    found |= {_NUMBER_WORDS[w] for w in re.findall(r"[a-z]+", low) if w in _NUMBER_WORDS}
    return found


def compare(a: str, b: str) -> str:
    """'same', 'maybe' (ask the AI), or 'different', judged from the two headlines alone."""
    na, nb = numbers(a), numbers(b)
    if na and nb and na != nb:
        return "different"
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return "different"
    shared = len(ta & tb)
    jaccard = shared / len(ta | tb)
    # Wrongly merging two different events hides news, while wrongly keeping one event apart
    # only shows a duplicate. So automatic merging needs near-identical words, or one headline
    # being the other plus a few extra words. A single swapped word ("Alpha bank" vs "Bravo bank",
    # which are different events; "passes" vs "approves", which are the same) goes to the AI.
    smaller = ta if len(ta) <= len(tb) else tb
    if jaccard >= SAME_JACCARD or (smaller <= (ta & tb) and len(smaller) >= MIN_SUBSET_WORDS):
        return "same"
    if jaccard >= NEAR_JACCARD and shared >= 2:
        return "maybe"
    return "different"


_SYSTEM = ("You decide whether two news headlines report the same specific event. Two different "
        "events of the same kind (for example, two separate data breaches at different "
        "companies) are NOT the same event. Answer with exactly one word: yes or no.")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:200]


def ask_same_event(client: LLMClient, a: str, b: str) -> bool:
    """True only if the model clearly says yes. Raises LLMError for provider problems."""
    reply = client.complete(_SYSTEM, f"Headline 1: {_clean(a)}\nHeadline 2: {_clean(b)}", max_tokens=5)
    return reply.strip().lower().startswith("yes")


def assign_stories(client: Optional[LLMClient] = None, max_ai_calls: int = MAX_AI_CALLS) -> dict:
    """Give every article that has a real headline and no story yet a story. Returns counts."""
    counts = {"articles": 0, "new_stories": 0, "joined": 0, "ai_asked": 0, "ai_joined": 0}
    pending = db.articles_without_story()          # oldest first
    if not pending:
        db.prune_empty_stories()
        return counts

    earliest = db.from_iso(pending[0]["published"])
    stories = db.stories_since((earliest - WINDOW) if earliest else None)
    ai_left = max_ai_calls if client is not None else 0

    for art in pending:
        counts["articles"] += 1
        published = db.from_iso(art["published"])
        best_same, best_maybe = None, None
        for story in stories:
            if art["source"] in story["sources"]:
                continue                                   # rule 3
            if published and story["first_published"] and abs(published - story["first_published"]) > WINDOW:
                continue                                   # rule 2
            verdict = compare(art["headline"], story["headline"])
            if verdict == "same":
                best_same = story
                break
            if verdict == "maybe" and best_maybe is None:
                best_maybe = story

        target, method = best_same, "title"
        if target is None and best_maybe is not None and ai_left > 0:
            try:
                ai_left -= 1
                counts["ai_asked"] += 1
                if ask_same_event(client, art["headline"], best_maybe["headline"]):
                    target, method = best_maybe, "ai"
                    counts["ai_joined"] += 1
            except LLMError:
                ai_left = 0                                # provider trouble: stop asking

        if target is not None:
            db.add_to_story(art["id"], target["id"], method, art["published"])
            target["sources"].add(art["source"])
            counts["joined"] += 1
        else:
            sid = db.create_story(art["id"], art["headline"], art["published"])
            stories.append({"id": sid, "headline": art["headline"], "first_published": published,
                            "sources": {art["source"]}})
            counts["new_stories"] += 1

    db.prune_empty_stories()
    return counts


if __name__ == "__main__":
    # `python dedupe.py` groups whatever is in the database now and lists the stories that more
    # than one source reported. Use it to check the rules against real data.
    db.init_db()
    print(assign_stories(None))
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT st.headline, COUNT(*) AS c, group_concat(a.source, ', ') AS srcs
            FROM stories st JOIN article_story s ON s.story_id = st.id
            JOIN articles a ON a.id = s.article_id
            GROUP BY st.id HAVING c > 1 ORDER BY c DESC"""
        ).fetchall()
    print(f"{len(rows)} stories were reported by more than one source")
    for r in rows:
        print(f"  {r['c']} sources: {r['headline']}  [{r['srcs']}]")