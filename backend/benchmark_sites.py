"""
Benchmark the site-fetching tool on a list of websites.

It answers two questions with measurements instead of guesses:
  1. How many of these sites does the fetcher actually get articles from, and why do the rest fail?
  2. How much would threading help?

Usage (from the backend folder):
    python benchmark_sites.py --limit 8                 # quick smoke test on the first 8 sites
    python benchmark_sites.py --compare                 # sequential sample + threaded run, then estimate the speedup
    python benchmark_sites.py --workers 1               # a full sequential run (slow: 10+ minutes for 50 sites)
    python benchmark_sites.py --workers 8               # a full threaded run
    python benchmark_sites.py --compare --enrich 3      # also download 3 articles per site to test author/text extraction

Options:
    sites file   one site per line, "https://example.com | category"; "#" starts a comment (default sites.txt)
    --days N     how far back to ask for articles (default 30)
    --out FILE   where to write the per-site CSV (default benchmark_results.csv)

Nothing is written to your database. A threaded run uses the fetcher as it is today (one shared
requests.Session), which works in practice but isn't guaranteed thread-safe; fixing that properly
is part of making threading permanent.
"""
import argparse
import csv
import random
import statistics
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import site_fetching as sf


@dataclass
class Row:
    category: str = ""
    url: str = ""
    domain: str = ""
    status: str = ""             # ok | no_articles | blocked | robots_blocked | unreachable | error
    method: str = ""             # wordpress | rss | sitemap | rss+sitemap | none
    articles: int = 0
    with_author: int = 0         # articles that already have an author (before any scraping)
    with_excerpt: int = 0        # articles that have a feed excerpt/summary
    placeholder_headlines: int = 0
    oldest: str = ""
    newest: str = ""
    requests: int = 0            # requests the fetcher made for this site
    robots_blocked: int = 0      # requests refused because of robots.txt
    failed_requests: int = 0     # requests that got no response at all
    status_codes: str = ""       # e.g. "200x3 404x2"
    fetch_seconds: float = 0.0
    enrich_tried: int = 0
    enrich_text_ok: int = 0
    enrich_author_gained: int = 0
    enrich_seconds: float = 0.0
    notes: str = ""
    error: str = ""


# ---------------------------------------------------------------- measuring requests per site

_local = threading.local()   # each worker thread keeps its own counters
_print_lock = threading.Lock()
_original_polite_get = sf.polite_get


def _instrumented_polite_get(url, params=None, timeout=15):
    """Wraps sf.polite_get to count requests, robots.txt refusals, failures, and status codes."""
    stats = _local.stats
    stats["requests"] += 1
    if not sf.get_robots(url).can_fetch(sf.USER_AGENT_TOKEN, url):
        stats["robots_blocked"] += 1
    resp = _original_polite_get(url, params=params, timeout=timeout)
    if resp is None:
        stats["failed"] += 1
    else:
        stats["codes"].append(resp.status_code)
    return resp


def _ascii(text: str) -> str:
    """Windows consoles can choke on unusual characters; keep console output plain."""
    return text.encode("ascii", "replace").decode("ascii")


# ---------------------------------------------------------------- loading the site list

def load_sites(path: Path) -> list[tuple[str, str]]:
    sites, seen = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        raw_url, _, category = line.partition("|")
        raw_url = raw_url.strip()
        if not raw_url.startswith(("http://", "https://")):
            raw_url = "https://" + raw_url
        parsed = urlparse(raw_url)
        domain = parsed.netloc.lower()
        if not domain or domain in seen:
            continue
        seen.add(domain)
        sites.append((f"{parsed.scheme}://{domain}/", category.strip() or "uncategorized"))
    return sites


# ---------------------------------------------------------------- benchmarking one site

def classify(row: Row, result, error: Optional[str], snapshot: dict) -> str:
    if error:
        return "error"
    if row.articles:
        return "ok"
    if snapshot["robots_blocked"]:
        return "robots_blocked"
    if result is not None and result.problem:
        if result.problem == "paywalled":
            return "paywalled"
        if result.problem == "blocked":
            return "blocked"
        return "unreachable"
    return "no_articles"


def benchmark_one(url: str, category: str, after: datetime, before: datetime,
                  enrich_count: int) -> Row:
    _local.stats = {"requests": 0, "robots_blocked": 0, "failed": 0, "codes": []}
    row = Row(category=category, url=url, domain=urlparse(url).netloc)
    result, error = None, None

    start = time.perf_counter()
    try:
        result = sf.fetch_from_site(url, after, before)
    except Exception as e:  # a benchmark must survive anything one site throws at it
        error = f"{type(e).__name__}: {e}"
    row.fetch_seconds = round(time.perf_counter() - start, 2)

    snapshot = {k: (list(v) if isinstance(v, list) else v) for k, v in _local.stats.items()}
    row.requests = snapshot["requests"]
    row.robots_blocked = snapshot["robots_blocked"]
    row.failed_requests = snapshot["failed"]
    row.status_codes = " ".join(
        f"{code}x{n}" for code, n in sorted(Counter(snapshot["codes"]).items())
    )

    if result is not None:
        articles = result.articles
        row.method = result.method
        row.articles = len(articles)
        row.with_author = sum(1 for a in articles if a.author)
        row.with_excerpt = sum(1 for a in articles if a.summary)
        row.placeholder_headlines = sum(1 for a in articles if a.headline_is_placeholder)
        dates = [a.published for a in articles if a.published]
        if dates:
            row.oldest = min(dates).date().isoformat()
            row.newest = max(dates).date().isoformat()
        row.notes = " | ".join(result.notes)

        # Optional: scrape a few articles to see how often author/body extraction works.
        if enrich_count and articles:
            sample = articles[:enrich_count]
            had_author = [bool(a.author) for a in sample]
            t0 = time.perf_counter()
            for article in sample:
                try:
                    sf.enrich_article(article)
                except Exception:
                    pass
            row.enrich_seconds = round(time.perf_counter() - t0, 2)
            row.enrich_tried = len(sample)
            row.enrich_text_ok = sum(1 for a in sample if a.text_body)
            row.enrich_author_gained = sum(
                1 for a, had in zip(sample, had_author) if a.author and not had
            )
    if error:
        row.error = error
    row.status = classify(row, result, error, snapshot)
    return row


# ---------------------------------------------------------------- running a batch

def run_batch(sites: list[tuple[str, str]], workers: int, after: datetime, before: datetime,
              enrich_count: int) -> tuple[list[Row], float]:
    # Start each batch cold, so a second batch doesn't get a head start from cached robots.txt files.
    sf._robots_cache.clear()
    sf._last_request.clear()

    rows: list[Row] = []
    total = len(sites)

    def report(row: Row) -> None:
        with _print_lock:
            rows.append(row)
            print(f"[{len(rows):>3}/{total}] {row.status:<14} {row.method or '-':<12} "
                  f"{row.articles:>4} articles {row.fetch_seconds:>6.1f}s  {row.domain}", flush=True)

    start = time.perf_counter()
    if workers <= 1:
        for url, category in sites:
            report(benchmark_one(url, category, after, before, enrich_count))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(benchmark_one, url, category, after, before, enrich_count)
                       for url, category in sites]
            for future in as_completed(futures):
                report(future.result())
    return rows, time.perf_counter() - start


# ---------------------------------------------------------------- reporting

def percentile(values: list[float], p: int) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]


def print_summary(rows: list[Row], wall: float, workers: int) -> None:
    n = len(rows)
    print("\n" + "=" * 78)
    print(f"RESULTS: {n} sites, {wall:.1f}s wall time ({wall / 60:.1f} min), {workers} worker(s)")
    print("=" * 78)

    print("\nOutcome per site:")
    for status, count in Counter(r.status for r in rows).most_common():
        print(f"  {status:<15} {count:>3}  ({100 * count / n:.0f}%)")

    ok = [r for r in rows if r.status == "ok"]
    if ok:
        print("\nHow the working sites were fetched:")
        for method, count in Counter(r.method for r in ok).most_common():
            print(f"  {method:<15} {count:>3}")

        total = sum(r.articles for r in ok)
        print(f"\nArticles found: {total} total, median {statistics.median(r.articles for r in ok):.0f} "
              f"per working site")
        print(f"  with an author already:  {100 * sum(r.with_author for r in ok) / total:.0f}%")
        print(f"  with a feed excerpt:     {100 * sum(r.with_excerpt for r in ok) / total:.0f}%")
        print(f"  headline guessed from URL (needs scraping): "
              f"{100 * sum(r.placeholder_headlines for r in ok) / total:.0f}%")

    tried = sum(r.enrich_tried for r in rows)
    if tried:
        print(f"\nScraping test ({tried} articles): "
              f"{100 * sum(r.enrich_text_ok for r in rows) / tried:.0f}% gave usable text, "
              f"{sum(r.enrich_author_gained for r in rows)} authors found that the feed didn't have")

    seconds = [r.fetch_seconds for r in rows]
    busy = sum(seconds)
    print(f"\nTime per site: median {statistics.median(seconds):.1f}s, "
          f"90th percentile {percentile(seconds, 90):.1f}s, slowest {max(seconds):.1f}s")
    print(f"  total busy time {busy:.0f}s vs wall time {wall:.0f}s "
          f"-> workers were effectively running about {busy / wall:.1f} at once")
    print("  slowest sites: " + ", ".join(
        f"{r.domain} ({r.fetch_seconds:.0f}s)" for r in sorted(rows, key=lambda r: -r.fetch_seconds)[:5]))

    print("\nBy category (working / total):")
    for category in sorted({r.category for r in rows}):
        group = [r for r in rows if r.category == category]
        print(f"  {category:<18} {sum(r.status == 'ok' for r in group):>2} / {len(group)}")

    failures = [r for r in rows if r.status != "ok"]
    if failures:
        print(f"\nSites that gave no articles ({len(failures)}):")
        for r in sorted(failures, key=lambda r: r.status):
            detail = r.error or r.notes or "-"
            print(f"  {r.status:<14} {r.domain:<28} codes: {r.status_codes or '-':<14} {_ascii(detail)[:60]}")


def write_csv(rows: list[Row], path: Path) -> None:
    # utf-8-sig so Excel opens it with the right encoding
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=[fld.name for fld in fields(Row)])
        writer.writeheader()
        for row in rows:
            writer.writerow(asdict(row))


# ---------------------------------------------------------------- main

def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Benchmark the site-fetching tool.")
    parser.add_argument("sites", nargs="?", default="sites.txt", help="file listing the sites")
    parser.add_argument("--days", type=int, default=30, help="timeframe to request (default 30)")
    parser.add_argument("--workers", type=int, default=None,
                        help="threads to use (1 = sequential; default 1, or 8 with --compare)")
    parser.add_argument("--compare", action="store_true",
                        help="sequential run on a random sample, threaded run on all, then compare")
    parser.add_argument("--seq-sample", type=int, default=10, help="sites in the sequential sample")
    parser.add_argument("--limit", type=int, default=None, help="only use the first N sites")
    parser.add_argument("--enrich", type=int, default=0, metavar="N",
                        help="also scrape N articles per site to test author/text extraction")
    parser.add_argument("--out", default="benchmark_results.csv", help="CSV output file")
    parser.add_argument("--seed", type=int, default=1, help="random seed for the sequential sample")
    args = parser.parse_args(argv)

    sites_path = Path(args.sites)
    if not sites_path.exists():
        print(f"Can't find {sites_path.resolve()}. Run this from the backend folder, "
              "or pass the path to your sites file.")
        return
    sites = load_sites(sites_path)
    if args.limit:
        sites = sites[: args.limit]
    if not sites:
        print("The sites file is empty.")
        return

    sf.polite_get = _instrumented_polite_get  # every fetch function looks this name up at call time

    before = datetime.now(timezone.utc)
    after = before - timedelta(days=args.days)
    workers = args.workers or (8 if args.compare else 1)
    print(f"{len(sites)} sites, asking for the past {args.days} days.\n")

    seq_wall = k = None
    if args.compare:
        k = min(args.seq_sample, len(sites))
        sample = random.Random(args.seed).sample(sites, k)
        print(f"PHASE 1 of 2: sequential baseline on {k} randomly chosen sites\n")
        _, seq_wall = run_batch(sample, 1, after, before, args.enrich)
        print(f"\nPHASE 2 of 2: all {len(sites)} sites with {workers} workers\n")

    rows, wall = run_batch(sites, workers, after, before, args.enrich)
    print_summary(rows, wall, workers)

    if args.compare:
        per_site = seq_wall / k
        estimate = per_site * len(sites)
        print("\n" + "=" * 78)
        print("DOES THREADING HELP?")
        print("=" * 78)
        print(f"  Sequential: {seq_wall:.0f}s for {k} sites = {per_site:.1f}s per site")
        print(f"              -> estimated {estimate / 60:.1f} min for {len(sites)} sites")
        print(f"  Threaded ({workers} workers): {wall / 60:.1f} min measured")
        print(f"  Speedup: about {estimate / wall:.1f}x")
        print(f"  (The sequential figure is an estimate from {k} sites. For an exact one, run with "
              f"--workers 1.)")

    out = Path(args.out)
    write_csv(rows, out)
    print(f"\nPer-site details written to {out.resolve()}")


if __name__ == "__main__":
    main()
