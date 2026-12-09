"""
SQLite storage layer. Every function opens its own short-lived connection, which keeps
things safe when FastAPI request threads and the background refresh thread both touch
the database.

Datetimes are stored as ISO-8601 UTC strings (e.g. 2026-10-17T14:30:00+00:00). Because
they all share one format, comparing them as strings sorts them chronologically.
"""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from site_fetching import Article, normalize_url

# Electron will set NEWS_APP_DATA_DIR to the OS app-data folder; in development we use ./data
DATA_DIR = Path(os.environ.get("NEWS_APP_DATA_DIR", "data"))
DB_PATH = DATA_DIR / "news.db"

DEFAULT_SETTINGS = {"days_back": "7", 
                    "max_stories": "20",
                    "ai_provider": "unset",
                    "ollama_model": "llama3.2:3b",
                    "onboarding_completed": "0",
                    "show_author": "1",
                    "show_date": "1",
                    "show_summary": "1",
                    "show_topics": "1"}

AI_PROVIDERS = ("unset", "anthropic", "ollama", "none")

SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    id               INTEGER PRIMARY KEY,
    url              TEXT NOT NULL UNIQUE,
    name             TEXT NOT NULL,          -- the domain; matches articles.source
    last_method      TEXT,                   -- 'wordpress', 'rss', 'rss+sitemap', ...
    last_fetched_at  TEXT,
    last_status      TEXT,                   -- ok | paywalled | blocked | robots | unreachable | error | no_feed | quiet
    last_error       TEXT,                   -- plain-language reason; NULL when ok
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS articles (
    id                       INTEGER PRIMARY KEY,
    url_key                  TEXT NOT NULL UNIQUE,   -- normalized URL, used for deduplication
    url                      TEXT NOT NULL,          -- original URL, used for linking out
    headline                 TEXT NOT NULL,
    source                   TEXT NOT NULL,
    author                   TEXT,
    published                TEXT NOT NULL,
    summary                  TEXT,
    text_body                TEXT,
    fetched_at               TEXT,
    headline_is_placeholder  INTEGER NOT NULL DEFAULT 0,
    enriched                 INTEGER NOT NULL DEFAULT 0,
    ai_summary               TEXT,   -- one-sentence summary written by the AI
    ai_status                TEXT,   -- NULL = not reviewed yet; 'analyzed', 'skipped', or 'failed'
    ai_topics_key            TEXT    -- the topic list the AI used; if topics change we re-review
    ai_model                 TEXT    -- which model wrote the ai_summary
);
CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(published);

-- One row per real-world event. article_story says which articles report it.
CREATE TABLE IF NOT EXISTS stories (
    id               INTEGER PRIMARY KEY,
    headline         TEXT NOT NULL,        -- the oldest article's headline
    first_published  TEXT NOT NULL,
    last_published   TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS article_story (
    article_id  INTEGER PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
    story_id    INTEGER NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    method      TEXT NOT NULL DEFAULT 'new'   -- 'new' (started the story), 'title', or 'ai'
);

CREATE INDEX IF NOT EXISTS idx_article_story_story ON article_story(story_id);

-- Which topics an article matched. 'method' records who decided ('keyword' now, 'agent' later).
CREATE TABLE IF NOT EXISTS article_topics (
    article_id  INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    topic_id    INTEGER NOT NULL REFERENCES topics(id)   ON DELETE CASCADE,
    score       REAL NOT NULL DEFAULT 1.0,
    method      TEXT NOT NULL DEFAULT 'keyword',
    PRIMARY KEY (article_id, topic_id, method)   -- a keyword match and an AI match can coexist
);

CREATE TABLE IF NOT EXISTS saved (
    article_id  INTEGER PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
    saved_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback (
    article_id  INTEGER PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
    relevant    INTEGER NOT NULL,        -- 1 = fits what I want, 0 = doesn't
    created_at  TEXT NOT NULL
);
"""


class DuplicateError(Exception):
    """Raised when adding a topic or source that already exists."""


# ---------------------------------------------------------------- connection + helpers

@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row            # rows behave like dicts: row["headline"]
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite ignores foreign keys unless asked
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def now_iso() -> str:
    return to_iso(datetime.now(timezone.utc))


def from_iso(s: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(s) if s else None


def _migrate(conn: sqlite3.Connection) -> None:
    """CREATE TABLE IF NOT EXISTS never alters a table that already exists, so databases
    created before the AI columns existed get them added here."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(articles)")}
    for column in ("ai_summary", "ai_status", "ai_topics_key", "ai_model"):
        if column not in existing:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {column} TEXT")
        source_cols = {row["name"] for row in conn.execute("PRAGMA table_info(sources)")}
    for column in ("last_status", "last_error"):
        if column not in source_cols:
            conn.execute(f"ALTER TABLE sources ADD COLUMN {column} TEXT")

    # article_topics originally keyed on (article_id, topic_id) only, which stopped a keyword
    # match and an AI match for the same topic from coexisting. Rebuild it with 'method' in the key.
    pk_columns = {row["name"] for row in conn.execute("PRAGMA table_info(article_topics)") if row["pk"]}
    if "method" not in pk_columns:
        conn.executescript("""
            ALTER TABLE article_topics RENAME TO article_topics_old;
            CREATE TABLE article_topics (
                article_id  INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
                topic_id    INTEGER NOT NULL REFERENCES topics(id)   ON DELETE CASCADE,
                score       REAL NOT NULL DEFAULT 1.0,
                method      TEXT NOT NULL DEFAULT 'keyword',
                PRIMARY KEY (article_id, topic_id, method)
            );
            INSERT INTO article_topics (article_id, topic_id, score, method)
                SELECT article_id, topic_id, score, method FROM article_topics_old;
            DROP TABLE article_topics_old;
        """)


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode = WAL")  # lets readers and a writer work concurrently
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.executemany(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", DEFAULT_SETTINGS.items()
        )

# ---------------------------------------------------------------- topics

def list_topics() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT id, name FROM topics ORDER BY name").fetchall()
    return [dict(r) for r in rows]


def add_topic(name: str) -> dict:
    name = name.strip()
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO topics (name, created_at) VALUES (?, ?)", (name, now_iso())
            )
            return {"id": cur.lastrowid, "name": name}
    except sqlite3.IntegrityError:
        raise DuplicateError(name)


def delete_topic(topic_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute("DELETE FROM topics WHERE id = ?", (topic_id,)).rowcount > 0

# ---------------------------------------------------------------- sources

def list_sources() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, url, name, last_method, last_fetched_at, last_status, last_error FROM sources ORDER BY name"
        ).fetchall()
    return [dict(r) for r in rows]


def add_source(url: str, name: str) -> dict:
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO sources (url, name, created_at) VALUES (?, ?, ?)",
                (url, name, now_iso()),
            )
            return {"id": cur.lastrowid, "url": url, "name": name, "last_method": None, "last_fetched_at": None}
    except sqlite3.IntegrityError:
        raise DuplicateError(url)


def delete_source(source_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute("DELETE FROM sources WHERE id = ?", (source_id,)).rowcount > 0


def mark_source_fetched(source_id: int, method: str, status: Optional[str] = None,
                        error: Optional[str] = None) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE sources SET last_method = ?, last_fetched_at = ?, last_status = ?, last_error = ? WHERE id = ?",
            (method, now_iso(), status, error, source_id),
        )


def get_source_by_url(url: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute("SELECT id, url, name FROM sources WHERE url = ?", (url,)).fetchone()
    return dict(row) if row else None

# ---------------------------------------------------------------- settings

def get_settings() -> dict:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    values = {r["key"]: r["value"] for r in rows}
    return {"days_back": int(values["days_back"]), "max_stories": int(values["max_stories"])}


def update_settings(days_back: int, max_stories: int) -> dict:
    with get_conn() as conn:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'days_back'", (str(days_back),))
        conn.execute("UPDATE settings SET value = ? WHERE key = 'max_stories'", (str(max_stories),))
    return get_settings()

def get_setting(key: str) -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is not None:
        return row["value"]
    if key in DEFAULT_SETTINGS:
        return DEFAULT_SETTINGS[key]
    raise KeyError(key)

def set_setting(key: str, value: str) -> None:
    if key not in DEFAULT_SETTINGS:
        raise KeyError(key)
    if key == "ai_provider" and value not in AI_PROVIDERS:
        raise ValueError(f"ai_provider must be one of {AI_PROVIDERS}")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)"
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

# ---------------------------------------------------------------- articles

# On conflict (same normalized URL) we merge instead of overwrite, so a skinny sitemap
# entry never erases an author or body text we already scraped.
UPSERT_ARTICLE = """
INSERT INTO articles (url_key, url, headline, source, author, published, summary, text_body, fetched_at, headline_is_placeholder, enriched)
VALUES (:url_key, :url, :headline, :source, :author, :published, :summary, :text_body, :fetched_at, :placeholder, :enriched)
ON CONFLICT(url_key) DO UPDATE SET
    headline  = CASE WHEN excluded.headline_is_placeholder = 0 THEN excluded.headline ELSE articles.headline END,
    published = CASE WHEN excluded.headline_is_placeholder = 0 THEN excluded.published ELSE articles.published END,
    headline_is_placeholder = CASE WHEN excluded.headline_is_placeholder = 0 THEN 0 ELSE articles.headline_is_placeholder END,
    author     = COALESCE(excluded.author, articles.author),
    summary    = COALESCE(NULLIF(excluded.summary, ''), articles.summary),
    text_body  = COALESCE(excluded.text_body, articles.text_body),
    fetched_at = excluded.fetched_at,
    enriched   = MAX(articles.enriched, excluded.enriched)
"""


def upsert_articles(articles: list[Article]) -> int:
    """Insert or merge articles. Returns how many were new."""
    new_count = 0
    with get_conn() as conn:
        for a in articles:
            if a.published is None:
                continue
            key = normalize_url(a.url)
            existed = conn.execute("SELECT 1 FROM articles WHERE url_key = ?", (key,)).fetchone()
            conn.execute(UPSERT_ARTICLE, {
                "url_key": key,
                "url": a.url,
                "headline": a.headline,
                "source": a.source,
                "author": a.author,
                "published": to_iso(a.published),
                "summary": a.summary,
                "text_body": a.text_body,
                "fetched_at": to_iso(a.fetched_at) if a.fetched_at else now_iso(),
                "placeholder": int(a.headline_is_placeholder),
                "enriched": int(a.enriched),
            })
            if not existed:
                new_count += 1
    return new_count


def window_articles(after: datetime, before: datetime) -> list[dict]:
    """Articles from approved sources inside the timeframe, with the text used for matching."""
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT id, headline, summary, text_body FROM articles
                WHERE published >= ? AND published <= ?
                AND source IN (SELECT name FROM sources)""",
            (to_iso(after), to_iso(before)),
        ).fetchall()
    return [dict(r) for r in rows]


def matched_unenriched(after: datetime, before: datetime, limit: int) -> list[tuple[int, Article]]:
    """Newest topic-matching articles we haven't scraped yet."""
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM articles a
                WHERE a.published >= ? AND a.published <= ? AND a.enriched = 0
                AND a.source IN (SELECT name FROM sources)
                AND EXISTS (SELECT 1 FROM article_topics x WHERE x.article_id = a.id)
                ORDER BY a.published DESC LIMIT ?""",
            (to_iso(after), to_iso(before), limit),
        ).fetchall()
    return [
        (r["id"], Article(
            url=r["url"], headline=r["headline"], source=r["source"],
            published=from_iso(r["published"]), author=r["author"],
            text_body=r["text_body"], summary=r["summary"],
            fetched_at=from_iso(r["fetched_at"]),
            headline_is_placeholder=bool(r["headline_is_placeholder"]),
            enriched=bool(r["enriched"]),
        ))
        for r in rows
    ]


def replace_matches_bulk(matches: dict[int, list[int]], method: str = "keyword") -> None:
    """For each article, replace its topic matches made by `method` with the given topic ids."""
    with get_conn() as conn:
        for article_id, topic_ids in matches.items():
            conn.execute(
                "DELETE FROM article_topics WHERE article_id = ? AND method = ?",
                (article_id, method),
            )
            conn.executemany(
                """INSERT OR IGNORE INTO article_topics (article_id, topic_id, score, method)
                    VALUES (?, ?, 1.0, ?)""",
                [(article_id, t, method) for t in topic_ids],
            )

# ---------------------------------------------------------------- reading articles for the UI

# Which topic matches count. Once the AI has analyzed an article, only its own ('agent')
# matches count, so it can overrule a keyword false positive. Before that, keyword matches count.
EFFECTIVE_MATCH = "(x.method = 'agent' OR COALESCE(a.ai_status, '') != 'analyzed')"

ARTICLE_SELECT = f"""
SELECT a.id, a.url, a.headline, a.source, a.author, a.published,
        COALESCE(a.ai_summary, a.summary) AS summary,
        (SELECT story_id FROM article_story WHERE article_id = a.id) AS story_id,
        EXISTS (SELECT 1 FROM saved s WHERE s.article_id = a.id) AS saved,
        (SELECT f.relevant FROM feedback f WHERE f.article_id = a.id) AS feedback,
        (SELECT GROUP_CONCAT(t.name, char(31)) FROM article_topics x
            JOIN topics t ON t.id = x.topic_id
            WHERE x.article_id = a.id AND {EFFECTIVE_MATCH}) AS topics
FROM articles a
"""

def _row_to_article_out(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["published"] = from_iso(d["published"])
    d["saved"] = bool(d["saved"])
    d["feedback"] = None if d["feedback"] is None else bool(d["feedback"])
    d["topics"] = d["topics"].split("\x1f") if d["topics"] else []
    return d


def query_feed(after: datetime, before: datetime, limit: int, include_rejected: bool = False) -> list[dict]:
    sql = ARTICLE_SELECT + f"""
        WHERE a.published >= :after AND a.published <= :before
            AND a.source IN (SELECT name FROM sources)
            AND EXISTS (SELECT 1 FROM article_topics x
                WHERE x.article_id = a.id AND {EFFECTIVE_MATCH})
    """
    if not include_rejected:
        sql += " AND NOT EXISTS (SELECT 1 FROM feedback f WHERE f.article_id = a.id AND f.relevant = 0)"
    sql += " ORDER BY a.published DESC LIMIT :limit"
    with get_conn() as conn:
        rows = conn.execute(
            sql, {"after": to_iso(after), "before": to_iso(before), "limit": limit}
        ).fetchall()
    return [_row_to_article_out(r) for r in rows]

FEED_CANDIDATE_CAP = 2000  # safety cap on articles considered before grouping into stories

def feed_candidates(after: datetime, before: datetime) -> list[dict]:
    """Every article that belongs in the feed (including thumbs-downed ones; ranking.py hides
    those, because a thumbs-down hides the whole story). Newest first."""
    sql = ARTICLE_SELECT + f"""
        WHERE a.published >= :after AND a.published <= :before
            AND a.source IN (SELECT name FROM sources)
            AND EXISTS (SELECT 1 FROM article_topics x
                WHERE x.article_id = a.id AND {EFFECTIVE_MATCH})
        ORDER BY a.published DESC LIMIT :cap
    """
    with get_conn() as conn:
        rows = conn.execute(sql, {"after": to_iso(after), "before": to_iso(before), "cap": FEED_CANDIDATE_CAP}).fetchall()
    return [_row_to_article_out(r) for r in rows]

def feedback_articles(limit: int = 500) -> list[dict]:
    """Articles you have given a thumbs up or down, most recent vote first."""
    sql = ARTICLE_SELECT + """
        WHERE a.id IN (SELECT article_id FROM feedback)
        ORDER BY (SELECT created_at FROM feedback WHERE article_id = a.id) DESC LIMIT :limit
    """
    with get_conn() as conn:
        rows = conn.execute(sql, {"limit": limit}).fetchall()
    return [_row_to_article_out(r) for r in rows]

DISPLAY_KEYS = ("show_author", "show_date", "show_summary", "show_topics")

def get_display() -> dict:
    return {k: get_setting(k) == "1" for k in DISPLAY_KEYS}


def set_display(values: dict) -> dict:
    for k in DISPLAY_KEYS:
        if k in values:
            set_setting(k, "1" if values[k] else "0")
    return get_display()

def query_saved() -> list[dict]:
    sql = ARTICLE_SELECT + """
        WHERE a.id IN (SELECT article_id FROM saved)
        ORDER BY (SELECT saved_at FROM saved WHERE article_id = a.id) DESC
    """
    with get_conn() as conn:
        rows = conn.execute(sql).fetchall()
    return [_row_to_article_out(r) for r in rows]

# ---------------------------------------------------------------- saving + feedback

def _article_exists(conn: sqlite3.Connection, article_id: int) -> bool:
    return conn.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone() is not None


def set_saved(article_id: int, saved: bool) -> bool:
    """Save or unsave an article. Returns False if the article doesn't exist."""
    with get_conn() as conn:
        if not _article_exists(conn, article_id):
            return False
        if saved:
            conn.execute(
                "INSERT OR IGNORE INTO saved (article_id, saved_at) VALUES (?, ?)",
                (article_id, now_iso()),
            )
        else:
            conn.execute("DELETE FROM saved WHERE article_id = ?", (article_id,))
    return True


def set_feedback(article_id: int, relevant: Optional[bool]) -> bool:
    """Record feedback (True/False), or clear it (None). Returns False if no such article."""
    with get_conn() as conn:
        if not _article_exists(conn, article_id):
            return False
        if relevant is None:
            conn.execute("DELETE FROM feedback WHERE article_id = ?", (article_id,))
        else:
            conn.execute(
                """INSERT INTO feedback (article_id, relevant, created_at) VALUES (?, ?, ?)
                    ON CONFLICT(article_id) DO UPDATE SET relevant = excluded.relevant, created_at = excluded.created_at""",
                (article_id, int(relevant), now_iso()),
            )
    return True

# ---------------------------------------------------------------- AI review bookkeeping

def topics_key(topics: list[dict]) -> str:
    """A fingerprint of the user's current topic list. If it changes, earlier AI reviews are
    stale (a new topic means old articles deserve another look), so they get re-reviewed."""
    return ",".join(sorted(t["name"].strip().lower() for t in topics))


def ai_candidates(after: datetime, before: datetime, key: str, limit: int) -> list[dict]:
    """
    Articles the AI should review: inside the timeframe, from approved sources, and either
    never reviewed or reviewed against an older topic list. Keyword-matched articles come
    first (likeliest hits), then newest first.
    """
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT a.*,
                    EXISTS (SELECT 1 FROM article_topics x
                        WHERE x.article_id = a.id AND x.method = 'keyword') AS keyword_matched
                FROM articles a
                WHERE a.published >= :after AND a.published <= :before
                    AND a.source IN (SELECT name FROM sources)
                    AND (a.ai_status IS NULL OR a.ai_topics_key IS NOT :key)
                ORDER BY keyword_matched DESC, a.published DESC
                LIMIT :limit""",
            {"after": to_iso(after), "before": to_iso(before), "key": key, "limit": limit},
        ).fetchall()
    return [
        {
            "id": r["id"],
            "ai_status": r["ai_status"],
            "keyword_matched": bool(r["keyword_matched"]),
            "article": Article(
                url=r["url"], headline=r["headline"], source=r["source"],
                published=from_iso(r["published"]), author=r["author"],
                text_body=r["text_body"], summary=r["summary"],
                fetched_at=from_iso(r["fetched_at"]),
                headline_is_placeholder=bool(r["headline_is_placeholder"]),
                enriched=bool(r["enriched"]),
            ),
        }
        for r in rows
    ]


def set_ai_status(article_id: int, status: str, key: str) -> None:
    """Record that the AI looked at this article without producing an analysis
    ('skipped' = triage said not worth reading, 'failed' = unusable reply or page error)."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE articles SET ai_status = ?, ai_topics_key = ? WHERE id = ?",
            (status, key, article_id),
        )


def save_ai_result(article_id: int, summary: str, topic_ids: list[int], key: str, model: Optional[str] = None) -> None:
    """Store the AI's summary and topic judgment together, in one transaction."""
    with get_conn() as conn:
        conn.execute(
            """UPDATE articles SET ai_summary = ?, ai_status = 'analyzed', ai_topics_key = ?, ai_model = ?
                WHERE id = ?""",
            (summary, key, model, article_id),
        )
        conn.execute(
            "DELETE FROM article_topics WHERE article_id = ? AND method = 'agent'", (article_id,)
        )
        conn.executemany(
            """INSERT OR IGNORE INTO article_topics (article_id, topic_id, score, method)
                VALUES (?, ?, 1.0, 'agent')""",
            [(article_id, t) for t in topic_ids],
        )

def count_articles() -> int:
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]

# ---------------------------------------------------------------- stories

def articles_without_story() -> list[dict]:
    """Articles with a real headline that are not in a story yet, oldest first."""
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT a.id, a.headline, a.source, a.published
                FROM articles a LEFT JOIN article_story s ON s.article_id = a.id
                WHERE s.article_id IS NULL AND a.headline_is_placeholder = 0
                ORDER BY a.published ASC, a.id ASC"""
        ).fetchall()
    return [dict(r) for r in rows]

def stories_since(after: Optional[datetime]) -> list[dict]:
    """Stories that began on or after `after` (all of them if None), each with the set of
    sources already in it, so the grouping code can enforce one article per source."""
    with get_conn() as conn:
        if after is None:
            rows = conn.execute("SELECT id, headline, first_published FROM stories").fetchall()
        else:
            rows = conn.execute(
                "SELECT id, headline, first_published FROM stories WHERE first_published >= ?",
                (to_iso(after),),
            ).fetchall()
        sources: dict[int, set] = {}
        for m in conn.execute(
            "SELECT s.story_id, a.source FROM article_story s JOIN articles a ON a.id = s.article_id"
        ):
            sources.setdefault(m["story_id"], set()).add(m["source"])
    return [
        {"id": r["id"], "headline": r["headline"], "first_published": from_iso(r["first_published"]),
            "sources": sources.get(r["id"], set())}
        for r in rows
    ]

def create_story(article_id: int, headline: str, published: str) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO stories (headline, first_published, last_published, created_at) VALUES (?, ?, ?, ?)",
            (headline, published, published, now_iso()),
        )
        conn.execute(
            "INSERT INTO article_story (article_id, story_id, method) VALUES (?, ?, 'new')",
            (article_id, cur.lastrowid),
        )
        return cur.lastrowid

def add_to_story(article_id: int, story_id: int, method: str, published: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO article_story (article_id, story_id, method) VALUES (?, ?, ?)",
            (article_id, story_id, method),
        )
        conn.execute(
            "UPDATE stories SET first_published = MIN(first_published, ?), "
            "last_published = MAX(last_published, ?) WHERE id = ?",
            (published, published, story_id),
        )


def prune_empty_stories() -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM stories WHERE id NOT IN (SELECT story_id FROM article_story)")