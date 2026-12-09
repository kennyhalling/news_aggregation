"""
Requirement test: 10 consecutive refreshes produce no duplicate stories.

The network is faked, but everything else is real: threaded fetch, topic matching, dedupe,
database writes and the feed endpoint. Each run, the fake sites return the SAME old articles
(as real sites do) plus a little new news, so we also prove re-fetching adds no duplicates.

Run:  python test_dedup_runs.py      (prints a table you can screenshot as evidence)
"""
import re
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import api
import db
import refresh
from site_fetching import Article, SiteResult

SOURCES = ["alpha-news.com", "bravo-times.com", "charlie-post.com", "delta-wire.com"]

# (headline per source) for one real-world event; each outlet words it a little differently.
EVENTS = [
    ["Microsoft confirms outage hit Outlook and Teams", "Microsoft confirms Outlook and Teams outage",
     "Microsoft confirms outage hit Outlook and Teams, says fix rolling out", None],
    ["Hackers breach regional hospital network in ransomware attack",
     "Hackers breach regional hospital network in ransomware attack, officials say", None, None],
    ["Chipmaker unveils new security processor", None, "Chipmaker unveils new security processor line", None],
    ["Researchers find critical flaw in popular router firmware", None, None, None],
]
NEW_EACH_RUN = "Security patch roundup number {n} released for enterprise software"


def _tokens(h):
    return set(re.findall(r"[a-z0-9]+", h.lower()))


def jaccard(a, b):
    a, b = _tokens(a), _tokens(b)
    return len(a & b) / len(a | b)


class TenRuns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(db, "DATA_DIR", Path(self.tmp.name)),
                  mock.patch.object(db, "DB_PATH", Path(self.tmp.name) / "news.db"),
                  mock.patch.object(api, "APP_TOKEN", None),
                  mock.patch.object(refresh.llm, "get_llm_client", return_value=None),
                  mock.patch.object(refresh, "_legacy_scrape_stage", lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)
        db.init_db()
        self.client = TestClient(api.app)
        self.client.post("/topics", json={"name": "security"})
        for s in SOURCES:
            db.add_source(s, s)
        self.run_no = 0
        self.t0 = datetime.now(timezone.utc) - timedelta(hours=30)

    def fake_fetch(self, url, after, before):
        idx = SOURCES.index(url)
        arts = []
        for e, headlines in enumerate(EVENTS):
            if headlines[idx]:
                arts.append(Article(url=f"https://{url}/event{e}", headline=headlines[idx], source=url,
                                    published=self.t0 + timedelta(hours=e * 2 + idx * 0.3), summary="security news"))
        for n in range(1, self.run_no + 1):  # one genuinely new, unrelated item per run, per site
            arts.append(Article(url=f"https://{url}/new{n}", headline=NEW_EACH_RUN.format(n=f"{n}-{url[:5]}x"),
                                source=url, published=datetime.now(timezone.utc) - timedelta(minutes=n),
                                summary="security"))
        return SiteResult(source=url, method="rss", articles=arts)

    def refresh_once(self):
        self.run_no += 1
        job = refresh.start_refresh()
        for _ in range(300):
            j = refresh.get_job(job["id"])
            if j["status"] in ("done", "error"):
                break
            time.sleep(0.1)
        self.assertEqual(j["status"], "done", j)

    def test_ten_consecutive_refreshes_have_no_duplicates(self):
        expected_events = len(EVENTS)
        print(f"\n{'run':>3} {'articles':>8} {'stories':>7} {'feed':>5}  duplicates")
        with mock.patch.object(refresh, "fetch_from_site", self.fake_fetch):
            self.client.put("/settings", json={"days_back": 7, "max_stories": 200})
            for run in range(1, 11):
                self.refresh_once()
                feed = self.client.get("/articles").json()
                dupes = []
                for i, a in enumerate(feed):
                    for b in feed[i + 1:]:
                        if jaccard(a["headline"], b["headline"]) >= 0.85:
                            dupes.append((a["headline"], b["headline"]))
                print(f"{run:>3} {db.count_articles():>8} {len(feed):>7} {len(feed):>5}  {len(dupes)}")
                # 1. same story never shows twice in the feed
                self.assertEqual(dupes, [], f"run {run}: duplicate entries in feed")
                # 2. no story holds two articles from the same outlet
                with db.get_conn() as conn:
                    bad = conn.execute("""SELECT s.story_id, a.source, COUNT(*) c FROM article_story s
                        JOIN articles a ON a.id = s.article_id GROUP BY s.story_id, a.source HAVING c > 1""").fetchall()
                self.assertEqual(len(bad), 0, f"run {run}: a story has two articles from one outlet")
                # 3. the known events collapse to exactly one entry each; new items add one each
                new_items = run * len(SOURCES)
                self.assertEqual(len(feed), expected_events + new_items, f"run {run}: wrong story count")


if __name__ == "__main__":
    unittest.main(verbosity=2)
