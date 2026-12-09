"""
Compare local models (through Ollama) against the results Claude already stored in your database.

The reference is whatever your earlier refreshes with Claude decided, so this costs nothing in
API credits. For each model it measures:
    - triage:   does it keep the articles Claude found relevant, and skip the ones Claude skipped?
    - analysis: does it pick the same topics Claude did? Does it return usable JSON?
    - summaries: are they short enough, and how do they read next to Claude's?
    - speed:    seconds per call, and an estimate for a whole refresh on this machine

"Agreement with Claude" is not the same as accuracy. Claude is the yardstick because it is
what you have today; your thumbs up/down labels are the better long-term ground truth.

Usage (from the backend folder, after refreshes done with Claude, and after `ollama pull <model>`):
    python compare_models.py --models llama3.2:3b qwen3:4b gemma3:4b
    python compare_models.py --models llama3.2:3b --limit 10      # quicker, rougher
"""
import argparse
import statistics
import time
from typing import Optional

import analyzer
import db
import llm
from llm import LLMError
from refresh import MAX_AI_ARTICLES
from site_fetching import Article


def _ascii(text: str) -> str:
    """Keep Windows consoles happy."""
    return text.encode("ascii", "replace").decode("ascii")


def _article(row) -> Article:
    keys = row.keys()
    return Article(
        url=row["url"], headline=row["headline"], source=row["source"], published=None,
        summary=row["summary"], text_body=row["text_body"] if "text_body" in keys else None,
    )


def load_reference(topics: list[dict], limit: int):
    """Articles Claude already reviewed against the CURRENT topic list (older reviews aren't comparable)."""
    key = db.topics_key(topics)
    with db.get_conn() as conn:
        analysis = conn.execute(
            """SELECT a.id, a.url, a.headline, a.source, a.summary, a.text_body, a.ai_summary,
                        (SELECT GROUP_CONCAT(x.topic_id) FROM article_topics x
                        WHERE x.article_id = a.id AND x.method = 'agent') AS ref_ids
                FROM articles a
                WHERE a.ai_status = 'analyzed' AND a.text_body IS NOT NULL AND a.ai_topics_key = ?
                ORDER BY a.published DESC LIMIT ?""",
            (key, limit),
        ).fetchall()
        relevant = conn.execute(
            """SELECT a.id, a.url, a.headline, a.source, a.summary FROM articles a
                WHERE a.ai_status = 'analyzed' AND a.ai_topics_key = ?
                    AND EXISTS (SELECT 1 FROM article_topics x WHERE x.article_id = a.id AND x.method = 'agent')
                ORDER BY a.published DESC LIMIT ?""",
            (key, limit),
        ).fetchall()
        skipped = conn.execute(
            """SELECT a.id, a.url, a.headline, a.source, a.summary FROM articles a
                WHERE a.ai_status = 'skipped' AND a.ai_topics_key = ?
                ORDER BY a.published DESC LIMIT ?""",
            (key, limit),
        ).fetchall()
    return analysis, relevant, skipped


def evaluate(model: str, topics: list[dict], analysis_rows, relevant_rows, skipped_rows,
                example_count: int) -> dict:
    client = llm.make_ollama_client(model)
    out: dict = {"model": model, "error": None}
    try:
        # Warm-up: the first call loads the model into memory, which would distort the timings.
        client.complete("Reply with the word OK.", "OK", max_tokens=5)

        # ---- triage: headline + excerpt only
        tp = fn = tn = fp = 0
        triage_times: list[float] = []
        for rows, truth in ((relevant_rows, True), (skipped_rows, False)):
            for row in rows:
                start = time.perf_counter()
                verdict = analyzer.triage_article(client, _article(row), topics)
                triage_times.append(time.perf_counter() - start)
                if truth:
                    tp += verdict
                    fn += not verdict
                else:
                    tn += not verdict
                    fp += verdict
        out["triage"] = {"tp": tp, "fn": fn, "tn": tn, "fp": fp, "times": triage_times}

        # ---- analysis: full text, topics + summary
        exact = ttp = tfp = tfn = unusable = 0
        analysis_times: list[float] = []
        words: list[int] = []
        examples: list[tuple[str, str, str]] = []
        for row in analysis_rows:
            reference = {int(i) for i in (row["ref_ids"] or "").split(",") if i}
            start = time.perf_counter()
            result = analyzer.analyze_article(client, _article(row), topics)
            analysis_times.append(time.perf_counter() - start)
            if result is None:
                unusable += 1
                continue
            predicted = set(result.topic_ids)
            exact += predicted == reference
            ttp += len(predicted & reference)
            tfp += len(predicted - reference)
            tfn += len(reference - predicted)
            words.append(len(result.summary.split()))
            if len(examples) < example_count:
                examples.append((row["headline"], row["ai_summary"] or "", result.summary))
        out["analysis"] = {"n": len(analysis_rows), "exact": exact, "tp": ttp, "fp": tfp, "fn": tfn,
                            "unusable": unusable, "times": analysis_times, "words": words,
                            "examples": examples}
    except LLMError as e:
        out["error"] = str(e)
    out["tokens"] = (client.input_tokens, client.output_tokens)
    return out


def _pct(numerator: int, denominator: int) -> str:
    return f"{100 * numerator / denominator:.0f}%" if denominator else "n/a"


def _median(values: list[float]) -> Optional[float]:
    return statistics.median(values) if values else None


def print_model_report(r: dict) -> None:
    print("\n" + "=" * 78)
    print(f"MODEL: {r['model']}")
    print("=" * 78)
    if r["error"]:
        print(f"  Could not run: {r['error']}")
        return

    t, a = r["triage"], r["analysis"]
    print(f"  Triage ({t['tp'] + t['fn']} relevant, {t['tn'] + t['fp']} irrelevant articles):")
    print(f"    kept the relevant ones:    {t['tp']}/{t['tp'] + t['fn']} ({_pct(t['tp'], t['tp'] + t['fn'])})"
            "   <- misses here are the costly mistakes")
    print(f"    skipped the irrelevant:    {t['tn']}/{t['tn'] + t['fp']} ({_pct(t['tn'], t['tn'] + t['fp'])})")
    print(f"  Analysis ({a['n']} articles):")
    print(f"    same topics as Claude:     {a['exact']}/{a['n']} ({_pct(a['exact'], a['n'])})")
    print(f"    topic precision / recall:  {_pct(a['tp'], a['tp'] + a['fp'])} / {_pct(a['tp'], a['tp'] + a['fn'])}")
    print(f"    unusable replies:          {a['unusable']}  (these fall back to keyword matching)")
    if a["words"]:
        within = sum(w <= 35 for w in a["words"])
        print(f"    summaries:                 median {statistics.median(a['words']):.0f} words, "
                f"{_pct(within, len(a['words']))} within the 35-word limit")
    print(f"  Speed: {_median(t['times']) or 0:.1f}s per triage, {_median(a['times']) or 0:.1f}s per analysis")
    print(f"  Tokens: {r['tokens'][0]:,} in / {r['tokens'][1]:,} out")

    for headline, claude_summary, local_summary in a["examples"]:
        print(f"\n  Example: {_ascii(headline)[:70]}")
        print(f"    Claude: {_ascii(claude_summary)}")
        print(f"    Local:  {_ascii(local_summary)}")


def print_comparison(results: list[dict]) -> None:
    ok = [r for r in results if not r["error"]]
    if len(ok) < 1:
        return
    print("\n" + "=" * 78)
    print("SIDE BY SIDE")
    print("=" * 78)
    print(f"{'model':<20}{'keeps relevant':>16}{'same topics':>13}{'unusable':>10}"
            f"{'triage s':>10}{'analysis s':>12}")
    for r in ok:
        t, a = r["triage"], r["analysis"]
        print(f"{r['model']:<20}{_pct(t['tp'], t['tp'] + t['fn']):>16}{_pct(a['exact'], a['n']):>13}"
                f"{a['unusable']:>10}{(_median(t['times']) or 0):>10.1f}{(_median(a['times']) or 0):>12.1f}")

    print(f"\nRough time for one full AI review of {MAX_AI_ARTICLES} articles (worst case: every "
            "article gets triage AND analysis; add 1-2s per article for downloading pages):")
    for r in ok:
        per_article = (_median(r["triage"]["times"]) or 0) + (_median(r["analysis"]["times"]) or 0)
        print(f"  {r['model']:<20} about {MAX_AI_ARTICLES * per_article / 60:.1f} minutes")


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Compare local models against Claude's stored results.")
    parser.add_argument("--models", nargs="+", default=None,
                        help="Ollama model tags to test (default: your NEWS_APP_OLLAMA_MODEL)")
    parser.add_argument("--limit", type=int, default=20,
                        help="articles per group: analysis, relevant, skipped (default 20)")
    parser.add_argument("--examples", type=int, default=3, help="side-by-side summaries to print")
    args = parser.parse_args(argv)

    topics = db.list_topics()
    if not topics:
        print("You have no topics yet. Add some in the app first.")
        return
    analysis, relevant, skipped = load_reference(topics, args.limit)
    if not analysis and not relevant and not skipped:
        print("No reference results found for your current topics.\n"
                "Run a refresh with Claude first (NEWS_APP_PROVIDER=anthropic), without changing your "
                "topics afterward, so there is something to compare against.")
        return

    print(f"Reference from Claude: {len(analysis)} analyzed articles, {len(relevant)} relevant "
            f"and {len(skipped)} skipped for triage.")
    models = args.models or [llm.make_ollama_client().model]
    running, installed = llm.ollama_status(llm.make_ollama_client().base_url)
    if not running:
        print("Can't reach Ollama. Install it from ollama.com and make sure it's running.")
        return
    print(f"Installed in Ollama: {', '.join(installed) or '(nothing yet)'}")

    results = []
    for model in models:
        if not llm.model_installed(installed, model):
            results.append({"model": model, "error": f"not installed. Run:  ollama pull {model}"})
        else:
            print(f"\nTesting {model} ...", flush=True)
            results.append(evaluate(model, topics, analysis, relevant, skipped, args.examples))
        print_model_report(results[-1])

    print_comparison(results)


if __name__ == "__main__":
    main()
