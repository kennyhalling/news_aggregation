"""
Pipeline:
1. Fetch every approved source and store the articles.
2. Keyword-match topics (cheap baseline; always runs).
3. AI stage. For the newest unreviewed articles:
    - quick triage on headline + excerpt (skipped for keyword matches, which are likely hits)
    - download the full text of promising articles
    - full analysis: which topics it is really about, plus a one-sentence summary
    Without an API key, we fall back to the old behavior: download keyword matches only.
4. Keyword-match again, now that full text exists for downloaded articles.
"""
import threading
# Module that provides way to run tasks in parallel within a single process
import uuid
# Generate unique identifiers to be used in things like sessions
from datetime import datetime, timedelta, timezone
from typing import Optional

import analyzer
import db
import llm
import matching
from llm import LLMClient, LLMError
from site_fetching import enrich_article, fetch_from_site
# Import necessary objects and functions from others files in the folder
from concurrent.futures import as_completed, ThreadPoolExecutor
from site_fetching import summarize_result
import dedupe

MAX_AI_ARTICLES = 40
FETCH_WORKERS = 8

_jobs: dict[str, dict] = {}
# dictionary of jobs that will run threads
_lock = threading.Lock()
# protects _jobs; the worker and API threads both touch it

def _fetch_one(src: dict, after: datetime, before: datetime):
    """Runs in a worker thread. Network only: never touches the database."""
    try:
        return src, fetch_from_site(src["url"], after, before), None
    except Exception as e:
        return src, None, e

def _snapshot(job: dict) -> dict:
    return {**job, "notes": list(job["notes"])}
# extracts current notes from a running job

def get_job(job_id: str) -> Optional[dict]:
    with _lock:
        job = _jobs.get(job_id)
        return _snapshot(job) if job else None
# get status of a job thread after locking it to the function while in use


def start_refresh() -> dict:
    with _lock:
        for job in _jobs.values():
            if job["status"] in ("queued", "running"):
                return _snapshot(job)
        job_id = uuid.uuid4().hex[:12]
        job = {
            "id": job_id, "status": "queued", "message": "Queued", "progress": 0.0,
            "notes": [], "new_articles": 0,
            "started_at": datetime.now(timezone.utc), "finished_at": None,
        }
        _jobs[job_id] = job
        snapshot = _snapshot(job)
    threading.Thread(target=_run, args=(job_id,), daemon=True).start()
    return snapshot
# Starts a refresh or return the one already running


def _update(job_id: str, **fields) -> None:
    with _lock:
        _jobs[job_id].update(fields)
# Updates current status of a job

def _note(job_id: str, text: str) -> None:
    with _lock:
        _jobs[job_id]["notes"].append(text)
# Add notes to a job

def _rematch(after: datetime, before: datetime) -> None:
    topics = db.list_topics()
    matches = {}
    for row in db.window_articles(after, before):
        parts = [row["headline"], row["summary"], (row["text_body"] or "")[:3000]]
        matches[row["id"]] = matching.keyword_matches(" ".join(p for p in parts if p), topics)
    db.replace_matches_bulk(matches)
# Update database with matches between articles and topics

def _legacy_scrape_stage(job_id: str, max_stories: int, after: datetime, before: datetime) -> None:
    candidates = db.matched_unenriched(after, before, limit=max_stories)
    for n, (_, article) in enumerate(candidates, start=1):
        _update(job_id, message=f"Reading article {n} of {len(candidates)}",
                progress=0.5 + 0.45 * n / len(candidates))
        try:
            enrich_article(article)
        except Exception as e:
            _note(job_id, f"Could not read {article.url} ({e})")
        article.enriched = True
        db.upsert_articles([article])
# Fallback topic matching when no AI is configured

def _ai_stage(job_id: str, client: LLMClient, topics: list[dict], after: datetime, before: datetime) -> None:
    key = db.topics_key(topics)
    candidates = db.ai_candidates(after, before, key, MAX_AI_ARTICLES)
    counts = {"analyzed": 0, "skipped": 0, "failed": 0}
    examples = db.feedback_articles(limit=20)

    for n, cand in enumerate(candidates, start=1):
        article, article_id = cand["article"], cand["id"]
        _update(job_id, message=f"AI reviewing article {n} of {len(candidates)}",
                progress=0.5 + 0.45 * n / len(candidates))
        try:
            # Triage: a cheap look at headline + excerpt, only for articles that keywords did
            # not already flag. Articles analyzed before (now stale) skip straight to analysis.
            if not cand["keyword_matched"] and cand["ai_status"] != "analyzed":
                if not analyzer.triage_article(client, article, topics):
                    db.set_ai_status(article_id, "skipped", key)
                    counts["skipped"] += 1
                    continue

            # Download the full page if we never have (this is the slow step).
            if not article.enriched:
                enrich_article(article)
                article.enriched = True  # mark as attempted, even if the page couldn't be read
                db.upsert_articles([article])

            result = analyzer.analyze_article(client, article, topics, examples)
        except LLMError as e:
            # Provider trouble (bad key, no network, rate limit) would hit every article, so
            # stop the AI stage. Keyword results from step 2 still stand.
            _note(job_id, f"AI review stopped early: {e}")
            return
        except Exception as e:  # one odd article must not stop the rest
            _note(job_id, f"Could not review {article.url} ({e})")
            db.set_ai_status(article_id, "failed", key)
            counts["failed"] += 1
            continue

        if result is None:  # model's reply stayed unusable; keywords decide for this article
            db.set_ai_status(article_id, "failed", key)
            counts["failed"] += 1
        else:
            db.save_ai_result(article_id, result.summary, result.topic_ids, key, model=getattr(client, "model", None))
            counts["analyzed"] += 1

    if candidates:
        _note(job_id, f"AI reviewed {len(candidates)} articles: {counts['analyzed']} analyzed, "
                    f"{counts['skipped']} skipped as unrelated, {counts['failed']} fell back to keywords.")

def latest_job() -> Optional[dict]:
    with _lock:
        if not _jobs:
            return None
        return _snapshot(max(_jobs.values(), key=lambda j: j["started_at"]))

def _run(job_id: str) -> None:
    try:
        _update(job_id, status="running", message="Starting…")
        settings = db.get_settings()
        sources = db.list_sources()
        topics = db.list_topics()
        client = llm.get_llm_client()  # None when no API key is configured
        before = datetime.now(timezone.utc)
        after = before - timedelta(days=settings["days_back"])

        # 1. Fetch every approved source (progress 0% -> 50%)
        new_total = 0
        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
            futures = [pool.submit(_fetch_one, s, after, before) for s in sources]
            for done_n, future in enumerate(as_completed(futures), start=1):
                src, result, err = future.result()
                _update(job_id, message=f"Fetched {done_n} of {len(sources)} sources",
                        progress=0.5 * done_n / len(sources))
                if err is not None:
                    db.mark_source_fetched(src["id"], "none", "error", f"Something went wrong reading this site ({err}).")
                    _note(job_id, f"{src['name']}: failed ({err})")
                    continue
                new_total += db.upsert_articles(result.articles)
                status, reason = summarize_result(result)
                db.mark_source_fetched(src["id"], result.method, status, reason)
                for note in result.notes:
                    _note(job_id, f"{src['name']}: {note}")

        # 2. Keyword baseline
        _update(job_id, message="Matching topics…", progress=0.5)
        _rematch(after, before)

        # 3. AI review (or the old keyword-only scraping if there's no key)
        if client is not None:
            _ai_stage(job_id, client, topics, after, before)
            if client.input_tokens or client.output_tokens:
                _note(job_id, f"AI usage this refresh: {client.input_tokens} input and "
                            f"{client.output_tokens} output tokens.")
        else:
            _note(job_id, "AI review is off, so only keyword matching was used.")
            _legacy_scrape_stage(job_id, settings["max_stories"], after, before)

        # 4. Keyword baseline again, now that downloaded articles have full text
        _rematch(after, before)

        # 5. Group articles about the same event into stories
        _update(job_id, message="Grouping duplicate stories…", progress=0.97)
        try:
            grouped = dedupe.assign_stories(client)
            if grouped["articles"]:
                _note(job_id, f"Grouped {grouped['articles']} new articles into "
                            f"{grouped['new_stories']} new stories ({grouped['joined']} joined an existing story).")
        except Exception as e:
            _note(job_id, f"Couldn't group duplicate stories ({e}).")
        
        _update(job_id, status="done", progress=1.0, new_articles=new_total,
                message=f"Done: {new_total} new articles")
        
    except Exception as e:
        _update(job_id, status="error", message=f"Refresh failed: {e}")
    finally:
        _update(job_id, finished_at=datetime.now(timezone.utc))