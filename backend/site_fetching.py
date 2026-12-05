"""
This is the tool that scrapes the web for news articles. It's the only thing that actually touches the news sites.
Notes:
    - Robots.txt files are going to prove difficult. How do I get around them ethically?
    - How much of the web is covered by just these three methods of scraping? What else can I add?

Order:
Wordpress API -> RSS/Atom -> sitemaps
Requirements:
    pip install requests beautifulsoup4 feedparser trafilatura defusedxml python-dateutil
"""

import gzip
# gzip module is a simple interface for compressing and decompressing data using the gzip format
import html
# allows manipultation of html data (translates special characters in ways I actually need)
import json
# allows program to work with json data
import time
# provides functions for working with time values and delays
from dataclasses import dataclass, field
# helps define classes that mainly store data by automatically defining methods like __init__
from datetime import datetime, timedelta, timezone
# timedelta is used to represent differences in time
from typing import Optional
# Support for "type hints"
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser
# urllib is a library that helps deal with urls and associated data like the robots.txt files of websites
import threading

import feedparser
# parse Atom and RSS feeds
import requests
# allows sending of http requests via Python
import trafilatura
# gather text from web and turns raw HTML into structured and meaningful data
from bs4 import BeautifulSoup
# parses HTML and XML documents
from dateutil import parser as dateparser
# Enhances Python's datetime module. Dateparser converts many date formates into usable datetime objects
from defusedxml import ElementTree as ET
# Python security library that hardens XML parsing by blocking dangerous contructs like external entities and excessive expansion

# configuration --------------------------------------------------------------

USER_AGENT_TOKEN = "MyNewsApp"
# App short name. Used by robots.txt files to determine if bot can access a website
HEADERS = {"User-Agent": f"{USER_AGENT_TOKEN}/0.1 (student project; contact: kennyhalling@gmail.com)"}
# Dictionary for HTTP headers
REQUEST_DELAY = 1.0
# Minimum time between two requests to the same website
MAX_FEEDS_PER_SITE = 3
# Caps feeds pulled from one site
MAX_SITEMAPS = 30
# Caps the sitemap files that can be downloaded per site per run of refresh.py
session = requests.Session()
session.headers.update(HEADERS)
# Creates one shared connection object that all requests use with the same header
_domain_locks: dict[str, threading.Lock] = {}
_registry_lock = threading.Lock()

# classes --------------------------------------------------------------------

@dataclass
class Article:
    url: str
    headline: str
    source: str
    published: Optional[datetime]
    author: Optional[str] = None
    text_body: Optional[str] = None
    summary: Optional[str] = None
    fetched_at: Optional[datetime] = None
    headline_is_placeholder: bool = False
    enriched: bool = False
# Class that defines an "article," which is the most granular version of what is shown to the user in a news feed

@dataclass
class SiteResult:
    source: str
    method: str
    articles: list[Article] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    problem: Optional[str] = None
# Class that defines the information pulled from a site and how it was obtained

# helpers ------------------------------------------------------------------------

def _domain_lock(domain: str) -> threading.Lock:
    with _registry_lock:
        return _domain_locks.setdefault(domain, threading.Lock())

def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
# Adds utc timezone info to a datetime object

def parse_date(string: Optional[str]) -> Optional[datetime]:
    if not string:
        return None
    try:
        return ensure_utc(dateparser.isoparse(string.strip()))
    except (ValueError, OverflowError):
        return None
# Pulls a datetime object out of a string variable

def clean_html(raw: Optional[str]) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
    text = text.replace("[…]", "").replace("[&hellip;]", "")
    return html.unescape(text).strip()
# Extracts html from raw data using BeautifulSoup and cleans it up

def normalize_url(url: str) -> str:
    p = urlparse(url)
    query = "&".join(q for q in p.query.split("&") if q and not q.lower().startswith("utm_"))
    path = p.path.rstrip("/") or "/"
    return urlunparse((p.scheme.lower(), p.netloc.lower(), path, "", query, ""))
# Normalizes url

SKIP_PATH_PARTS = ("/tag/", "/tags/", "/category/", "/categories/", "/author/", "/authors/", "/topic/", "/page/")

def looks_like_non_article(url: str) -> bool:
    path = urlparse(url).path.lower()
    if path.strip("/") == "":
        return True
    return any(part in path for part in SKIP_PATH_PARTS)
# Filters out non-articles

def slug_to_title(url: str) -> str:
    segments = [s for s in urlparse(url).path.split("/") if s]
    if not segments:
        return ""
    slug = segments[-1].rsplit(".", 1)[0]
    if slug.isdigit():
        return ""
    return slug.replace("-", " ").replace("_", " ").title()
# Turns identifying parts of the web address (a slug) into titles for the stories in the news feed

# fetching --------------------------------------------------------------------

_last_request: dict[str, float] = {}
_robots_cache: dict[str, RobotFileParser] = {}

def get_robots(url: str) -> RobotFileParser:
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    if base in _robots_cache:
        return _robots_cache[base]

    rp = RobotFileParser()
    try:
        resp = session.get(base + "/robots.txt", timeout=10)
        if resp.status_code == 200:
            rp.parse(resp.text.splitlines())
        elif resp.status_code in (401, 403):
            rp.disallow_all = True
        else:
            rp.allow_all = True
    except requests.RequestException:
        rp.allow_all = True
    _robots_cache[base] = rp
    return rp
# Function to get rules of conduct from a website's robots.txt (also saves what it finds in a cache so the function doesn't have to run every time for the same 'base')

def polite_get(url: str, params: Optional[dict] = None, timeout: int = 15) -> Optional[requests.Response]:
    if not get_robots(url).can_fetch(USER_AGENT_TOKEN, url):
        print(f" robots.txt disallows {url}")
        return None

    domain = urlparse(url).netloc
    with _domain_lock(domain):
        wait = REQUEST_DELAY - (time.monotonic() - _last_request.get(domain, 0.0))
        if wait > 0:
            time.sleep(wait)
        try:
            resp = session.get(url, params=params, timeout=timeout)
        except requests.RequestException as e:
            print(f" request failed for {url}: {e}")
            resp = None
        _last_request[domain] = time.monotonic()
    return resp
# First checks if robots.txt allows fetching and then fetches raw data if it can

def fetch_homepage(site_url: str) -> tuple[Optional[BeautifulSoup], Optional[str]]:
    resp = polite_get(site_url, timeout=10)
    if resp is None:
        if not get_robots(site_url).can_fetch(USER_AGENT_TOKEN, site_url):
            return None, "robots"    
        return None, "unreachable"          # timeout, network error, or robots.txt
    if resp.status_code == 402:
        return None, "paywalled"            # 402 = Payment Required
    if resp.status_code in (401, 403):
        return None, "blocked"              # site refuses automated readers
    if not resp.ok:
        return None, f"http_{resp.status_code}"
    return BeautifulSoup(resp.text, "html.parser"), None
# Converts raw data from polite.get into BeautifulSoup that is usable

# WordPress API Method ---------------------------------------------------------------

def check_for_api(soup: BeautifulSoup, site_url: str) -> Optional[str]:
    tag = soup.find("link", rel="https://api.w.org/")
    if not tag or not tag.get("href"):
        return None
    root = urljoin(site_url, tag["href"])
    return root if root.endswith("/") else root + "/"
# Checks if fetched BeautifulSoup has a link to a Wordpress api and returns a usable link to that api or nothing if it finds nothing

def parse_wp_post(p: dict, source_name: str) -> Optional[Article]:
    url = p.get("link")
    title = clean_html((p.get("title") or {}).get("rendered"))
    date_gmt = p.get("date_gmt")
    if not url or not title or not date_gmt:
        return None
    try:
        published = datetime.fromisoformat(date_gmt).replace(tzinfo=timezone.utc)
    except ValueError:
        print(f"Value error for {source_name} in 'parse_wp_post' function")
        return None
    authors = (p.get("_embedded") or {}).get("author") or []
    author = authors[0].get("name") if authors and isinstance(authors[0], dict) else None

    return Article(
        url=url, headline=title, source=source_name, published=published, author=author,
        summary=clean_html((p.get("excerpt") or {}).get("rendered")),
        fetched_at=datetime.now(timezone.utc),
    )
# Converts dictionary representing a post into an Article object as defined above

def fetch_wordpress(api_root: str, source_name: str, after: datetime, before: datetime,
                    topic: Optional[str] = None) -> list[Article]:
    fmt = "%Y-%m-%dT%H:%M:%S"
    params = {
        "after": (after - timedelta(days=1)).strftime(fmt),
        "before": (before + timedelta(days=1)).strftime(fmt),
        "per_page": 100,
        "_embed": "author",
    }
    if topic:
        params["search"] = topic

    endpoint = api_root + "wp/v2/posts"
    articles: list[Article] = []
    page, total_pages = 1, 1

    while page <= total_pages:
        params["page"] = page
        resp = polite_get(endpoint, params=params)
        if resp is None or resp.status_code != 200:
            break
        total_pages = int(resp.headers.get("X-WP-TotalPages", 1))
        try:
            posts = resp.json()
        except ValueError:
            print(f"Value error for {source_name} in 'fetch_wordpress' function")
            break
        for p in posts:
            article = parse_wp_post(p, source_name)
            if article and after <= article.published <= before:
                articles.append(article)
        page += 1
    return articles
# Fetches data from API within timeframe and returns a list of articles by extracting them with the parse_wp_post function

# RSS / Atom Method -----------------------------------------------------------------------

def discover_feed_urls(soup: BeautifulSoup, site_url: str) -> list[str]:
    feeds = []
    for tag in soup.find_all("link", rel="alternate"):
        if tag.get("type") in ("application/rss+xml", "application/atom+xml") and tag.get("href"):
            if "comment" in (tag.get("title") or "").lower():
                continue
            feeds.append(urljoin(site_url, tag["href"]))
    if not feeds:
        feeds = [urljoin(site_url, p) for p in ("/feed", "/rss", "/rss.xml", "/feed.xml")]
    return list(dict.fromkeys(feeds))
# Checks soup for references to RSS feeds and extracts them if found

def fetch_rss(feed_url: str, source_name: str, after: datetime, before: datetime) -> tuple[list[Article], Optional[datetime]]:
    resp = polite_get(feed_url)
    if resp is None or not resp.ok:
        return [], None

    parsed = feedparser.parse(resp.content)
    if parsed.bozo and not parsed.entries:
        return [], None

    articles: list[Article] = []
    oldest: Optional[datetime] = None
    for entry in parsed.entries:
        url = entry.get("link")
        title = clean_html(entry.get("title"))
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        if not url or not title or not stamp:
            continue

        published = datetime(*stamp[:6], tzinfo=timezone.utc)
        oldest = published if oldest is None else min(oldest, published)
        if not (after <= published <= before):
            continue

        articles.append(Article(
            url=url, headline=title, source=source_name, published=published,
            author=entry.get("author") or None,
            summary=clean_html(entry.get("summary"))[:500],
            fetched_at=datetime.now(timezone.utc),
        ))
    return articles, oldest
# Takes a feed, checks with robots.txt if it can scrape it, and extracts any article within timeframe into a list of articles that it returns

# Sitemaps Method ----------------------------------------------------------------------------

SKIP_SITEMAP_NAMES = ("tag", "categor", "author", "image", "video", "attachment", "taxonomy")

def find_sitemaps(site_url: str) -> list[str]:
    declared = get_robots(site_url).site_maps()
    if declared:
        return declared
    p = urlparse(site_url)
    return [f"{p.scheme}://{p.netloc}/sitemap.xml"]
# Checks if robots.txt has a sitemap and returns a link to it if it does

def fetch_sitemap(sitemap_url: str, source_name: str, after: datetime, before: datetime, budget: Optional[list[int]] = None, depth: int =0) -> list[Article]:
    if budget is None:
        budget = [MAX_SITEMAPS]
    if budget[0] <= 0 or depth > 2:
        return []
    budget[0] -= 1

    resp = polite_get(sitemap_url, timeout=30)
    if resp is None or not resp.ok:
        return []

    data = resp.content
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except OSError:
            print(f"OS Error for {source_name} in 'fetch_sitemap' function")
            return []
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError):
        return []

    if root.tag.endswith("sitemapindex"):
        articles: list[Article] = []
        for sm in root.findall("{*}sitemap"):
            loc = (sm.findtext("{*}loc") or "").strip()
            lastmod = parse_date(sm.findtext("{*}lastmod"))
            if not loc or any(w in loc.lower() for w in SKIP_SITEMAP_NAMES):
                continue
            if lastmod and lastmod < after:
                continue
            articles += fetch_sitemap(loc, source_name, after, before, budget, depth + 1)
        return articles

    articles = []
    for url_el in root.findall("{*}url"):
        loc = (url_el.findtext("{*}loc") or "").strip()
        if not loc or looks_like_non_article(loc):
            continue

        news_title = clean_html(url_el.findtext("{*}news/{*}title"))
        published = (parse_date(url_el.findtext("{*}news/{*}publication_date"))) or parse_date(url_el.findtext("{*}lastmod"))
        if published is None or not (after <= published <= before):
            continue

        articles.append(Article(
            url=loc,
            headline=news_title or slug_to_title(loc),
            source=source_name,
            published=published,
            fetched_at=datetime.now(timezone.utc),
            headline_is_placeholder=not news_title,
        ))
    return articles
# Collects articles from a sitemap

def fetch_via_sitemaps(site_url: str, source_name: str, after: datetime, before: datetime) -> list[Article]:
    budget = [MAX_SITEMAPS]
    articles: list[Article] = []
    for sm in find_sitemaps(site_url):
        articles += fetch_sitemap(sm, source_name, after, before, budget)
    return articles
# Compiles all articles from all fetches sitemaps on a website

# Article Enrichment -----------------------------------------------------------------------------------

def enrich_article(article: Article) -> Article:
    resp = polite_get(article.url, timeout=20)
    if resp is None or not resp.ok:
        return article
    try:
        extracted = trafilatura.extract(resp.text, output_format="json", with_metadata=True)
        data = json.loads(extracted) if extracted else None
    except Exception:
        data = None
    if not data:
        return article

    if article.headline_is_placeholder and data.get("title"):
        article.headline = data["title"]
        article.headline_is_placeholder = False
        article.published = parse_date(data.get("date")) or article.published
    article.author = article.author or data.get("author") or None
    article.text_body = article.text_body or data.get("text")
    article.enriched = True
    return article
# Gives an article more descriptors to work with if collecting them didn't fill out the object properly

def enrich_articles(articles: list[Article] ,limit: int = 20) -> list[Article]:
    for a in [a for a in articles if not a.enriched][:limit]:
        enrich_article(a)
    return articles
# Enriches all articles in a list (max 20)

def filter_by_date(articles: list[Article], after: datetime, before: datetime) -> list[Article]:
    return [a for a in articles if a.published and after <= a.published <= before]
# Filters list of articles to be within a certain timeframe

# Orchestrator ---------------------------------------------------------------------------------------------
PROBLEM_NOTES = {
    "paywalled": "This site requires a subscription, so its articles can't be read.",
    "blocked": "This site blocks automated readers.",
    "robots": "This site's robots.txt asks automated readers to stay away, so the app respects that.",
    "unreachable": "Couldn't connect to this site. It may be down, very slow, or offline.",
}

def problem_note(problem: Optional[str]) -> str:
    if problem in PROBLEM_NOTES:
        return PROBLEM_NOTES[problem]
    if problem and problem.startswith("http_"):
        return f"The site returned an error (HTTP {problem[5:]})."
    return "Something went wrong reading this site."


def summarize_result(result: SiteResult) -> tuple[str, Optional[str]]:
    """(status, plain-language reason). The reason is None when everything worked."""
    if result.problem:
        return (result.problem if result.problem in PROBLEM_NOTES else "error"), problem_note(result.problem)
    if result.articles:
        return "ok", None
    if result.method == "none":
        return "no_feed", "No WordPress API, feed, or sitemap with articles was found on this site."
    return "quiet", "This site's feed works, but nothing was published in this timeframe."

def fetch_from_site(site_url: str, after: datetime, before: datetime,
                    topic: Optional[str] = None) -> SiteResult:
    after, before = ensure_utc(after), ensure_utc(before)
    source = urlparse(site_url).netloc
    result = SiteResult(source=source, method="none")

    soup, problem = fetch_homepage(site_url)
    if soup is None:
        result.problem = problem
        result.notes.append(problem_note(problem))
        return result

    # Try Wordpress API
    api_root = check_for_api(soup, site_url)
    if api_root:
        wp_articles = fetch_wordpress(api_root, source, after, before, topic)
        if wp_articles:
            result.method = "wordpress"
            result.articles = wp_articles
            return result
        result.notes.append("WordPress API found but returned nothing (blocked or empty);" \
        "trying feeds and sitemaps.")

    # Try RSS/Atom Feed
    merged: dict[str, Article] = {}
    deepest: Optional[datetime] = None
    for feed_url in discover_feed_urls(soup, site_url)[:MAX_FEEDS_PER_SITE]:
        arts, oldest = fetch_rss(feed_url, source, after, before)
        if oldest is not None:
            deepest = oldest if deepest is None else min(deepest, oldest)
        for a in arts:
            merged.setdefault(normalize_url(a.url), a)
    methods = ["rss"] if deepest is not None else []

    # Try Sitemaps
    rss_covers_window = deepest is not None and deepest <= after
    if not rss_covers_window:
        sitemap_articles = fetch_via_sitemaps(site_url, source, after, before)
        if sitemap_articles:
            methods.append("sitemap")
        for a in sitemap_articles:
            merged.setdefault(normalize_url(a.url), a)

    result.articles = sorted(merged.values(), key=lambda a: a.published, reverse=True)
    result.method = "+".join(methods) if methods else "none"

    if not result.articles:
        result.notes.append("No WordPress API, feed, or sitemap returned articles for this window.")
    else:
        earliest = min(a.published for a in result.articles)
        if earliest - after > timedelta(days=2):
            result.notes.append(f"Earliest article found is {earliest:%Y-%m-%d}; "
                                f"older history may not be available from this source.")
    if any(a.headline_is_placeholder for a in result.articles):
        result.notes.append("Some headlines are guessed from URLs until the pages are enriched.")
    return result

# Main --------------------------------------------------------------------------------

def main():
    sites = [
        "https://techcrunch.com",
        "https://www.securityweek.com/",
        "https://www.schneier.com/",
        "https://www.npr.org",
    ]
    before = datetime.now(timezone.utc)
    after = before - timedelta(days=30)

    for site in sites:
        print(f"\n=== {site}")
        result = fetch_from_site(site, after, before)
        print(f"{result.source}: {len(result.articles)} articles via {result.method}")
        for note in result.notes:
            print(f"  note: {note}")

        sample = result.articles[:3]
        enrich_articles(sample, limit=3)
        for a in sample:
            print(f"  {a.published:%Y-%m-%d} | {a.headline} | {a.author} | {a.url}")


if __name__ == "__main__":
    main()