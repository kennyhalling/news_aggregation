import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import db
import dedupe
from llm import LLMClient, LLMError
from site_fetching import Article

T0 = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)


class FakeAI(LLMClient):
    """Answers every yes/no question with `answer`, and counts how often it was asked."""
    model = "fake"

    def __init__(self, answer="yes", error=None):
        super().__init__()
        self.answer, self.error, self.calls = answer, error, 0

    def complete(self, system, user, max_tokens=500, json_schema=None):
        self.calls += 1
        if self.error:
            raise self.error
        return self.answer


class TestCompare(unittest.TestCase):
    def test_reworded_headline_from_another_outlet_is_the_same(self):
        self.assertEqual(dedupe.compare("Microsoft confirms outage hit Outlook and Teams",
                                        "Microsoft confirms Outlook and Teams outage"), "same")

    def test_trailing_site_name_is_ignored(self):
        self.assertEqual(dedupe.compare("Senate passes $1.2 trillion spending bill",
                                        "Senate passes $1.2 trillion spending bill - Reuters"), "same")

    def test_word_order_does_not_matter(self):
        self.assertEqual(dedupe.compare("SpaceX launches Starship on seventh test flight",
                                        "SpaceX Starship seventh test flight launches"), "same")

    def test_one_swapped_word_is_left_to_the_ai(self):
        self.assertEqual(dedupe.compare("Hackers breach Alpha bank, steal customer data",
                                        "Hackers breach Bravo bank, steal customer data"), "maybe")
        self.assertEqual(dedupe.compare("Senate passes $1.2 trillion spending bill",
                                        "Senate approves $1.2 trillion spending bill"), "maybe")

    def test_different_numbers_mean_different_events(self):
        # These two are 95% similar as text. They are different CISA announcements.
        self.assertEqual(dedupe.compare("CISA Adds Two Known Exploited Vulnerabilities to Catalog",
                                        "CISA Adds Three Known Exploited Vulnerabilities to Catalog"), "different")

    def test_same_kind_of_event_at_different_companies_is_only_a_maybe(self):
        self.assertEqual(dedupe.compare("Hackers breach Acme bank, steal customer data",
                                        "Hackers breach Globex retailer, steal customer data"), "maybe")

    def test_unrelated_headlines(self):
        self.assertEqual(dedupe.compare("OpenAI releases new model",
                                        "Stock markets fall on inflation fears"), "different")


class TestAssignStories(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(db, "DATA_DIR", Path(self.tmp.name)),
                mock.patch.object(db, "DB_PATH", Path(self.tmp.name) / "news.db")):
            p.start()
            self.addCleanup(p.stop)
        db.init_db()
        self.n = 0

    def add(self, headline, source, hours, placeholder=False):
        self.n += 1
        db.upsert_articles([Article(url=f"https://{source}/a{self.n}", headline=headline, source=source,
                                    published=T0 + timedelta(hours=hours),
                                    headline_is_placeholder=placeholder)])

    def stories(self):
        """[(headline, sorted sources)] for every story, oldest first."""
        with db.get_conn() as conn:
            rows = conn.execute(
                """SELECT st.id, st.headline, group_concat(a.source) srcs FROM stories st
                JOIN article_story s ON s.story_id = st.id JOIN articles a ON a.id = s.article_id
                GROUP BY st.id ORDER BY st.id""").fetchall()
        return [(r["headline"], sorted(r["srcs"].split(","))) for r in rows]

    def test_same_event_from_three_sources_is_one_story(self):
        self.add("Microsoft confirms outage hit Outlook and Teams", "theverge.com", 0)
        self.add("Microsoft confirms Outlook and Teams outage", "techcrunch.com", 2)
        self.add("Microsoft confirms Outlook and Teams outage - Reuters", "reuters.com", 5)
        dedupe.assign_stories(None)
        self.assertEqual(len(self.stories()), 1)
        self.assertEqual(self.stories()[0][1], ["reuters.com", "techcrunch.com", "theverge.com"])

    def test_one_source_never_fills_a_story_twice(self):
        self.add("Microsoft confirms Outlook and Teams outage", "theverge.com", 0)
        self.add("Microsoft confirms Outlook and Teams outage", "theverge.com", 3)
        dedupe.assign_stories(None)
        self.assertEqual(len(self.stories()), 2)

    def test_daily_templated_posts_from_one_source_stay_separate(self):
        # Real pattern from the app's own database: CISA posts this headline almost daily.
        self.add("CISA Adds One Known Exploited Vulnerability to Catalog", "www.cisa.gov", 0)
        self.add("CISA Adds One Known Exploited Vulnerability to Catalog", "www.cisa.gov", 24)
        self.add("CISA Adds Two Known Exploited Vulnerabilities to Catalog", "www.cisa.gov", 48)
        dedupe.assign_stories(None)
        self.assertEqual(len(self.stories()), 3)

    def test_articles_more_than_three_days_apart_are_different_stories(self):
        self.add("Microsoft confirms Outlook and Teams outage", "theverge.com", 0)
        self.add("Microsoft confirms Outlook and Teams outage", "techcrunch.com", 24 * 5)
        dedupe.assign_stories(None)
        self.assertEqual(len(self.stories()), 2)

    def test_guessed_headlines_are_left_alone(self):
        self.add("Cisa Adds Two Known Exploited Vulnerabilities Catalog", "www.cisa.gov", 0, placeholder=True)
        counts = dedupe.assign_stories(None)
        self.assertEqual(counts["articles"], 0)
        self.assertEqual(self.stories(), [])

    def test_running_again_changes_nothing(self):
        self.add("Microsoft confirms outage hit Outlook and Teams", "theverge.com", 0)
        self.add("Microsoft confirms Outlook and Teams outage", "techcrunch.com", 2)
        dedupe.assign_stories(None)
        first = self.stories()
        for _ in range(9):                                  # ten runs in total
            counts = dedupe.assign_stories(None)
            self.assertEqual(counts["articles"], 0)
        self.assertEqual(self.stories(), first)

    def test_near_miss_without_ai_stays_separate(self):
        self.add("Hackers breach Acme bank, steal customer data", "krebsonsecurity.com", 0)
        self.add("Hackers breach Globex retailer, steal customer data", "bleepingcomputer.com", 2)
        dedupe.assign_stories(None)
        self.assertEqual(len(self.stories()), 2)

    def test_near_miss_is_joined_when_the_ai_says_yes(self):
        self.add("Fed holds interest rates steady", "ap.org", 0)
        self.add("Federal Reserve holds rates steady", "reuters.com", 1)
        ai = FakeAI("yes")
        counts = dedupe.assign_stories(ai)
        self.assertEqual((ai.calls, counts["ai_joined"], len(self.stories())), (1, 1, 1))

    def test_near_miss_stays_apart_when_the_ai_says_no(self):
        self.add("Fed holds interest rates steady", "ap.org", 0)
        self.add("Federal Reserve holds rates steady", "reuters.com", 1)
        ai = FakeAI("no")
        dedupe.assign_stories(ai)
        self.assertEqual((ai.calls, len(self.stories())), (1, 2))

    def test_provider_error_stops_asking_but_still_finishes(self):
        for i, name in enumerate(("Alpha", "Bravo", "Charlie", "Delta")):
            self.add(f"Hackers breach {name} bank, steal customer data", f"site{i}.com", i)
        ai = FakeAI(error=LLMError("bad key", kind="auth"))
        counts = dedupe.assign_stories(ai)
        self.assertEqual(ai.calls, 1)                       # gave up after the first failure
        self.assertEqual(counts["articles"], 4)

    def test_ai_questions_are_capped(self):
        for i, name in enumerate(("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot")):
            self.add(f"Hackers breach {name} bank, steal customer data", f"site{i}.com", i)
        ai = FakeAI("no")
        dedupe.assign_stories(ai, max_ai_calls=2)
        self.assertEqual(ai.calls, 2)


if __name__ == "__main__":
    unittest.main()