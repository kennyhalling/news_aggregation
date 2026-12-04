import html
import re

_FOOTER = re.compile(r"\s*The post .*? appeared first on .*$", re.IGNORECASE)
_READ_MORE = re.compile(r"\s*(\[?(…|\.\.\.)\]?\s*)?(Read more|Continue reading)\b.*$", re.IGNORECASE)
_SENTENCE_END = re.compile(r'(?<=[.!?])\s+(?=[A-Z0-9"“‘(])')


def plain_summary(text, max_chars: int = 240) -> str:
    """One clean sentence (or two short ones) from an excerpt or article body."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)          # strip HTML tags
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    text = _FOOTER.sub("", text)                    # "The post X appeared first on Y."
    text = _READ_MORE.sub("", text).strip()
    if not text:
        return ""

    sentences = _SENTENCE_END.split(text)
    summary, i = sentences[0], 1
    while len(summary) < 60 and i < len(sentences):  # avoid one-word "sentences" like "U.S."
        summary += " " + sentences[i]
        i += 1

    if len(summary) > max_chars:
        summary = summary[:max_chars].rsplit(" ", 1)[0] + "…"
    return summary