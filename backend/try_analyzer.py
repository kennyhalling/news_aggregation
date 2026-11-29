"""
Try the analyzer on articles in your database, side by side with keyword matching.

Usage (from the backend folder, after running at least one refresh):
    python try_analyzer.py               # the 5 newest articles that already have scraped text
    python try_analyzer.py 20            # the 20 newest of those
    python try_analyzer.py 20 --scrape   # the 20 newest articles of ANY kind; downloads the text
                                         # of any that were never scraped (and saves it)

Why --scrape exists: a normal refresh only downloads the full text of articles whose headline or
feed excerpt already matched a topic by keyword. Without --scrape this script can only analyze
those, so it can never show you what the AI finds that keywords missed.
"""
import argparse

import analyzer
import db
import llm
import matching
from llm import LLMError
from site_fetching import Article, enrich_article


def main() -> None:
    parser = argparse.ArgumentParser(description="Try the analyzer on stored articles.")
    parser.add_argument("count", nargs="?", type=int, default=5, help="how many articles (default 5)")
    parser.add_argument("--scrape", action="store_true",
                        help="download text for articles that were never scraped")
    args = parser.parse_args()

    client = llm.get_llm_client()
    if client is None:
        print("No AI provider is set up. Choose one in the app's setup screen, or while "
              "developing, put ANTHROPIC_API_KEY (or NEWS_APP_PROVIDER=ollama) in backend/.env.")
        return

    topics = db.list_topics()
    if not topics:
        print("You have no topics yet. Add some in the app first.")
        return

    with db.get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        with_text = conn.execute(
            "SELECT COUNT(*) FROM articles WHERE text_body IS NOT NULL"
        ).fetchone()[0]
        where = "" if args.scrape else "WHERE text_body IS NOT NULL"
        rows = conn.execute(
            f"""SELECT url, headline, source, author, published, summary, text_body,
                       headline_is_placeholder, enriched
                FROM articles {where} ORDER BY published DESC LIMIT ?""",
            (args.count,),
        ).fetchall()

    print(f"Database: {total} articles, {with_text} with scraped text, {total - with_text} without.")
    if not args.scrape and with_text < args.count:
        print(f"Only {with_text} have text, so only those can be analyzed. "
              "Add --scrape to include the rest.")
    if not rows:
        print("Nothing to analyze. Run a refresh in the app first.")
        return

    names = {t["id"]: t["name"] for t in topics}
    print(f"Model: {getattr(client, 'model', '?')}")
    print(f"Your topics: {', '.join(t['name'] for t in topics)}\n")

    for row in rows:
        article = Article(
            url=row["url"], headline=row["headline"], source=row["source"],
            published=db.from_iso(row["published"]), author=row["author"],
            summary=row["summary"], text_body=row["text_body"],
            headline_is_placeholder=bool(row["headline_is_placeholder"]),
            enriched=bool(row["enriched"]),
        )

        print("=" * 78)
        print(article.headline)
        print(f"  {article.source}")

        # What the refresh pipeline saw BEFORE deciding whether to scrape: headline + excerpt only.
        kw_pipeline = matching.keyword_matches(f"{article.headline} {article.summary or ''}", topics)

        if args.scrape and article.text_body is None:
            print("  (downloading article text...)")
            enrich_article(article)
            if article.text_body is not None:
                db.upsert_articles([article])  # keep it, so later runs don't re-download
            else:
                print("  (couldn't read the page; analyzing headline and excerpt only)")

        kw_full = matching.keyword_matches(
            f"{article.headline} {article.summary or ''} {(article.text_body or '')[:3000]}", topics
        )
        print(f"  keywords, headline+excerpt only (what the refresh decided on): "
              f"{[names[i] for i in kw_pipeline] or 'none'}")
        print(f"  keywords, including full text:                                 "
              f"{[names[i] for i in kw_full] or 'none'}")

        try:
            result = analyzer.analyze_article(client, article, topics)
        except LLMError as e:
            print(f"\nStopping: {e}")
            return

        if result is None:
            print("  AI analysis: (reply was unusable, would fall back to keywords)")
        else:
            print(f"  AI analysis: {result.topic_names or 'none'}")
            print(f"  AI summary:  {result.summary}")

    print("\n" + "=" * 78)
    print(f"Tokens used: {client.input_tokens} in, {client.output_tokens} out")


if __name__ == "__main__":
    main()