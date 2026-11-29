"""
Topic matching. Right now this is a plain keyword baseline. Later, the AI agent replaces
(or supplements) this: it will write rows to article_topics with method='agent'.
Keeping the baseline also gives you something to compare the agent against in your evaluation.
"""
import re


def keyword_matches(text: str, topics: list[dict]) -> list[int]:
    """Return the ids of topics whose name appears in `text` as a whole word or phrase."""
    matched = []
    for topic in topics:
        # (?<!\w) and (?!\w) mean "not surrounded by word characters". Unlike \b, they also
        # work for topics that start or end with symbols, such as "C++".
        pattern = r"(?<!\w)" + re.escape(topic["name"]) + r"(?!\w)"
        if re.search(pattern, text, re.IGNORECASE):
            matched.append(topic["id"])
    return matched
