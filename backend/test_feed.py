"""Tests for story-grouped feed, feedback ranking, and display settings."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import api
import db
import ranking
from site_fetching import Article

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def art(id, headline, source, hours_ago, story_id=None, feedback=None, topics=("Security",), summary="s"):
    return {"id": id, "url": f"https://{source}/{id}", "headline": headline, "source": source,
            "published": NOW - timedelta(hours=hours_ago), "story_id": story_id, "feedback": feedback,
            "topics": list(topics), "summary": summary, "saved": False}


class TestRanking(unittest.TestCase):
    def rank(self, arts, profile=None, limit=10, **kw):
        return ranking.rank_stories(arts, profile or {}, NOW, 7, limit, **kw)

    def test_story_members_become_one_entry_with_also_reported_by(self):
        out = self.rank([art(1, "Outage hits Teams", "a.com", 5, story_id=1),
                         art(2, "Teams outage", "b.com", 3, story_id=1),
                         art(3, "Other thing", "c.com", 1)])
        self.assertEqual(len(out), 2)
        story = next(s for s in out if s["id"] in (1, 2))
        self.assertEqual(len(story["also_reported_by"]), 1)

    def test_articles_without_a_story_stand_alone(self):
        out = self.rank([art(1, "One", "a.com", 1), art(2, "Two", "a.com", 2)])
        self.assertEqual(len(out), 2)

    def test_thumbs_down_hides_the_whole_story(self):
        arts = [art(1, "Outage hits Teams", "a.com", 5, story_id=1, feedback=False),
                art(2, "Teams outage", "b.com", 3, story_id=1)]
        self.assertEqual(self.rank(arts), [])
        self.assertEqual(len(self.rank(arts, include_rejected=True)), 1)

    def test_newer_ranks_first_with_no_feedback(self):
        out = self.rank([art(1, "Old", "a.com", 48), art(2, "New", "b.com", 1)])
        self.assertEqual([s["id"] for s in out], [2, 1])

    def test_liked_words_lift_an_older_story_above_a_newer_one(self):
        liked = [art(10, "Ransomware gang hits hospital", "x.com", 100, feedback=True)]
        disliked = [art(11, "Celebrity gossip roundup", "y.com", 100, feedback=False)]
        profile = ranking.build_profile(liked + disliked)
        out = self.rank([art(1, "Ransomware attack on school district", "a.com", 20),
                         art(2, "Celebrity gossip tonight", "b.com", 2)], profile)
        self.assertEqual(out[0]["id"], 1)

    def test_limit_counts_stories_not_articles(self):
        arts = [art(i, f"Story {i}", f"s{i}.com", i) for i in range(1, 6)]
        arts += [art(20 + i, f"Story 1 again {i}", f"t{i}.com", 1, story_id=7) for i in range(3)]
        self.assertEqual(len(self.rank(arts, limit=3)), 3)

    def test_profile_is_empty_without_feedback(self):
        self.assertEqual(ranking.build_profile([art(1, "x", "a.com", 1)]), {})


class TestFeedApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(db, "DATA_DIR", Path(self.tmp.name)),
                  mock.patch.object(db, "DB_PATH", Path(self.tmp.name) / "news.db"),
                  mock.patch.object(api, "APP_TOKEN", None)):
            p.start()
            self.addCleanup(p.stop)
        db.init_db()
        self.client = TestClient(api.app)
        self.client.post("/topics", json={"name": "Outage"})
        for s in ("a.com", "b.com", "c.com"):
            db.add_source(s, s)

    def add(self, headline, source, hours_ago):
        db.upsert_articles([Article(
            url=f"https://{source}/{abs(hash(headline))}", headline=headline, source=source,
            published=datetime.now(timezone.utc) - timedelta(hours=hours_ago), summary="")])

    def group(self, ids, headline):
        sid = db.create_story(ids[0], headline, "2026-12-06T00:00:00+00:00")
        for i in ids[1:]:
            db.add_to_story(i, sid, "title", "2026-12-06T00:00:00+00:00")

    def feed(self, **params):
        return self.client.get("/articles", params=params).json()

    def seed(self):
        self.add("Teams outage hits Microsoft users", "a.com", 5)
        self.add("Microsoft Teams outage hits users", "b.com", 3)
        self.add("Different Outage at a bank", "c.com", 1)
        db.replace_matches_bulk({1: [1], 2: [1], 3: [1]})
        self.group([1, 2], "Teams outage")

    def test_feed_returns_one_entry_per_story(self):
        self.seed()
        feed = self.feed()
        self.assertEqual(len(feed), 2)
        story = next(f for f in feed if f["also_reported_by"])
        self.assertEqual(len(story["also_reported_by"]), 1)
        self.assertEqual(story["also_reported_by"][0]["source"] in ("a.com", "b.com"), True)

    def test_thumbs_down_removes_story_then_show_hidden_brings_it_back(self):
        self.seed()
        self.client.put("/articles/1/feedback", json={"relevant": False})
        self.assertEqual(len(self.feed()), 1)
        self.assertEqual(len(self.feed(include_rejected="true")), 2)

    def test_max_stories_limits_stories(self):
        self.seed()
        self.client.put("/settings", json={"days_back": 7, "max_stories": 1})
        self.assertEqual(len(self.feed()), 1)

    def test_display_settings_default_on_and_persist(self):
        self.assertEqual(self.client.get("/display").json(),
                         {"show_author": True, "show_date": True, "show_summary": True, "show_topics": True})
        r = self.client.put("/display", json={"show_author": False, "show_date": True,
                                              "show_summary": False, "show_topics": True})
        self.assertEqual(r.json()["show_author"], False)
        self.assertEqual(self.client.get("/display").json()["show_summary"], False)


class TestFeedbackExamplesInPrompt(unittest.TestCase):
    def test_prompt_includes_examples_only_when_given(self):
        import analyzer
        a = Article(url="https://x.com/1", headline="H", source="x.com", published=NOW, text_body="body")
        topics = [{"id": 1, "name": "Security"}]
        plain = analyzer._build_user_prompt(a, topics, 1000)
        self.assertNotIn("Reader feedback", plain)
        ex = [{"headline": "Good one", "feedback": True}, {"headline": "Bad one", "feedback": False}]
        withex = analyzer._build_user_prompt(a, topics, 1000, ex)
        self.assertIn("Good one", withex)
        self.assertIn("Bad one", withex)
        self.assertLess(withex.index("Reader feedback"), withex.index("<article>"))


if __name__ == "__main__":
    unittest.main()
