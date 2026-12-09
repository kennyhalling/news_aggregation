"""
FastAPI app. Run from the backend folder with:
    uvicorn api:app --reload --port 8000
then open http://127.0.0.1:8000/docs to try every endpoint from your browser.
"""
import os
import platform
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import ai_check
import db
import keystore
import llm
import refresh
import ollama_pull
import ranking
from site_fetching import fetch_from_site, summarize_result
import catalog

APP_TOKEN = os.environ.get("NEWS_APP_TOKEN")


def require_token(x_app_token: Optional[str] = Header(default=None)) -> None:
    if APP_TOKEN and x_app_token != APP_TOKEN:
        raise HTTPException(status_code=401, detail="Missing or invalid app token")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="News Aggregator API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "null"],
    allow_methods=["*"],
    allow_headers=["*"],
)

router = APIRouter(dependencies=[Depends(require_token)])

# ---------------------------------------------------------------- request / response models
# Pydantic reads these type hints at runtime and rejects bad input automatically.

class TopicIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)

class TopicOut(BaseModel):
    id: int
    name: str

class SourceIn(BaseModel):
    url: str = Field(min_length=3, max_length=300)

class SourceOut(BaseModel):
    id: int
    url: str
    name: str
    last_method: Optional[str] = None
    last_fetched_at: Optional[str] = None
    last_status: Optional[str] = None
    last_error: Optional[str] = None 

class SettingsModel(BaseModel):
    days_back: int = Field(ge=1, le=365)
    max_stories: int = Field(ge=1, le=200)

class AIConfigOut(BaseModel):
    provider: str
    ollama_model: str
    has_api_key: bool
    key_source: Optional[str] = None

class AIConfigIn(BaseModel):
    provider: Literal["anthropic", "ollama", "none"]
    ollama_model: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9._:/-]{1,100}$")

class AIKeyIn(BaseModel):
    api_key: str

class AITestIn(BaseModel):
    provider: Literal["anthropic", "ollama"]
    api_key: Optional[str] = None
    ollama_model: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9._:/-]{1,100}$")

class AITestOut(BaseModel):
    ok: bool
    kind: Optional[str] = None
    message: str
    seconds: Optional[float] = None
    first_seconds: Optional[float] = None
    estimate_minutes: Optional[float] = None
    summary: Optional[str] = None

class OllamaStateOut(BaseModel):
    state: str
    installed: bool
    running: bool
    model: str
    models: list[str]

class OnboardingModel(BaseModel):
    completed: bool

class FeedbackIn(BaseModel):
    relevant: bool

class AlsoReported(BaseModel):
    source: str
    url: str
    headline: str

class ArticleOut(BaseModel):
    id: int
    url: str
    headline: str
    source: str
    author: Optional[str] = None
    published: datetime
    summary: Optional[str] = None
    topics: list[str]
    saved: bool
    feedback: Optional[bool] = None  # True = relevant, False = not relevant, None = no feedback yet
    also_reported_by: list[AlsoReported] = []  # other outlets covering the same story

class DisplayModel(BaseModel):
    show_author: bool = True
    show_date: bool = True
    show_summary: bool = True
    show_topics: bool = True

class JobOut(BaseModel):
    id: str
    status: str  # queued | running | done | error
    message: str
    progress: float
    notes: list[str]
    new_articles: int
    started_at: datetime
    finished_at: Optional[datetime] = None

class SourceTestOut(BaseModel):
    ok: bool
    status: str
    message: str
    method: str
    count: int
    sample: list[str]

class CatalogEntry(BaseModel):
    name: str
    url: str
    category: str
    description: str
    last_verified: str

# ---------------------------------------------------------------- health (no token needed)

@app.get("/health")
def health():
    return {"status": "ok"}

# ---------------------------------------------------------------- topics

@router.get("/topics", response_model=list[TopicOut])
def get_topics():
    return db.list_topics()


@router.post("/topics", response_model=TopicOut, status_code=201)
def create_topic(body: TopicIn):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Topic name can't be blank")
    try:
        return db.add_topic(name)
    except db.DuplicateError:
        raise HTTPException(409, "You already have that topic")


@router.delete("/topics/{topic_id}", status_code=204)
def remove_topic(topic_id: int):
    if not db.delete_topic(topic_id):
        raise HTTPException(404, "Topic not found")

# ---------------------------------------------------------------- sources

def normalize_source_url(raw: str) -> tuple[str, str]:
    """Turn 'techcrunch.com' or 'https://techcrunch.com/some/page' into (url, domain)."""
    raw = raw.strip()
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    parsed = urlparse(raw)
    if not parsed.netloc or "." not in parsed.netloc:
        raise ValueError("That doesn't look like a website address")
    return f"{parsed.scheme}://{parsed.netloc}/", parsed.netloc


@router.get("/sources", response_model=list[SourceOut])
def get_sources():
    return db.list_sources()


@router.post("/sources", response_model=SourceOut, status_code=201)
def create_source(body: SourceIn):
    try:
        url, name = normalize_source_url(body.url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    try:
        return db.add_source(url, name)
    except db.DuplicateError:
        raise HTTPException(409, "You already added that source")


@router.delete("/sources/{source_id}", status_code=204)
def remove_source(source_id: int):
    if not db.delete_source(source_id):
        raise HTTPException(404, "Source not found")

@router.get("/sources/recommended", response_model=list[CatalogEntry])
def recommended_sources():
    return catalog.load_catalog()

# ---------------------------------------------------------------- settings

@router.get("/settings", response_model=SettingsModel)
def get_settings():
    return db.get_settings()


@router.put("/settings", response_model=SettingsModel)
def put_settings(body: SettingsModel):
    return db.update_settings(body.days_back, body.max_stories)

# AI setup --------------------------------------------------------------------

def _ai_config() -> dict:
    return {
        "provider": db.get_setting("ai_provider"),
        "ollama_model": db.get_setting("ollama_model"),
        "has_api_key": keystore.has_api_key(),
        "key_source": keystore.key_source(),
    }

@router.get("/ai/config", response_model=AIConfigOut)
def get_ai_config():
    return _ai_config()

@router.put("/ai/config", response_model=AIConfigOut)
def put_ai_config(body: AIConfigIn):
    if body.provider == "anthropic" and not keystore.has_api_key():
        raise HTTPException(400, "Save your Claude API key first.")
    db.set_setting("ai_provider", body.provider)
    if body.ollama_model:
        db.set_setting("ollama_model", body.ollama_model)
    return _ai_config()

@router.put("/ai/key", response_model=AIConfigOut)
def put_ai_key(body: AIKeyIn):
    try:
        keystore.set_api_key(body.api_key)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except keystore.KeyStoreError as e:
        raise HTTPException(503, str(e))
    return _ai_config()

@router.delete("/ai/key", response_model=AIConfigOut)
def delete_ai_key():
    try:
        keystore.delete_api_key()
    except keystore.KeyStoreError as e:
        raise HTTPException(503, str(e))
    return _ai_config()

@router.post("/ai/test", response_model=AITestOut)
def test_ai(body: AITestIn):
    if body.provider == "anthropic":
        try:
            key = keystore.clean_key(body.api_key) if body.api_key else keystore.get_api_key()
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not key:
            raise HTTPException(400, "There's no API key to test yet.")
        return ai_check.check_client(llm.make_anthropic_client(key))

    model = body.ollama_model or db.get_setting("ollama_model")
    client = llm.make_ollama_client(model)
    client.timeout = 120.0
    result = ai_check.check_client(client)
    if not result["ok"] and result["kind"] == "not_running" and not llm.ollama_installed():
        result.update(kind="not_installed", message="Ollama isn't installed on this computer yet.")
    return result

@router.get("/ai/ollama", response_model=OllamaStateOut)
def get_ollama_state(model: Optional[str] = None):
    return llm.ollama_state(model or db.get_setting("ollama_model"), llm.ollama_base_url())

@router.get("/onboarding", response_model=OnboardingModel)
def get_onboarding():
    return {"completed": db.get_setting("onboarding_completed") == "1"}

@router.put("/onboarding", response_model=OnboardingModel)
def put_onboarding(body: OnboardingModel):
    db.set_setting("onboarding_completed", "1" if body.completed else "0")
    return {"completed": body.completed}

@router.post("/ai/ollama/pull")
def start_ollama_pull():
    ollama_pull.start(db.get_setting("ollama_model"))
    return ollama_pull.snapshot()

@router.get("/ai/ollama/pull")
def get_ollama_pull():
    return ollama_pull.snapshot()

# ---------------------------------------------------------------- refresh jobs

@router.post("/refresh", response_model=JobOut)
def start_refresh():
    if not db.list_sources():
        raise HTTPException(400, "Add at least one source first")
    if not db.list_topics():
        raise HTTPException(400, "Add at least one topic first")
    return refresh.start_refresh()


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str):
    job = refresh.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job

# ---------------------------------------------------------------- articles, saved, feedback

@router.get("/articles", response_model=list[ArticleOut])
def get_articles(include_rejected: bool = False):
    """The feed: articles from approved sources matching your topics, within your timeframe."""
    settings = db.get_settings()
    before = datetime.now(timezone.utc)
    after = before - timedelta(days=settings["days_back"])
    candidates = db.feed_candidates(after, before)
    profile = ranking.build_profile(db.feedback_articles())
    return ranking.rank_stories(candidates, profile, before, settings["days_back"], settings["max_stories"], include_rejected)

@router.get("/display", response_model=DisplayModel)
def get_display():
    return db.get_display()

@router.put("/display", response_model=DisplayModel)
def put_display(body: DisplayModel):
    return db.set_display(body.model_dump())

@router.get("/saved", response_model=list[ArticleOut])
def get_saved():
    return db.query_saved()

@router.post("/articles/{article_id}/save", status_code=204)
def save_article(article_id: int):
    if not db.set_saved(article_id, True):
        raise HTTPException(404, "Article not found")


@router.delete("/articles/{article_id}/save", status_code=204)
def unsave_article(article_id: int):
    if not db.set_saved(article_id, False):
        raise HTTPException(404, "Article not found")


@router.put("/articles/{article_id}/feedback", status_code=204)
def give_feedback(article_id: int, body: FeedbackIn):
    if not db.set_feedback(article_id, body.relevant):
        raise HTTPException(404, "Article not found")


@router.delete("/articles/{article_id}/feedback", status_code=204)
def clear_feedback(article_id: int):
    if not db.set_feedback(article_id, None):
        raise HTTPException(404, "Article not found")

@router.get("/diagnostics")
def diagnostics():
    """What the developer needs to debug a tester's problem. Never includes keys or article text."""
    sources = db.list_sources()
    return {
        "app_version": os.environ.get("NEWS_APP_VERSION", "dev"),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "ai": _ai_config(),
        "settings": db.get_settings(),
        "counts": {"topics": len(db.list_topics()), "sources": len(sources),
                "articles": db.count_articles()},
        "sources": [{"name": s["name"], "last_method": s["last_method"],
                "last_fetched_at": s["last_fetched_at"], "last_status": s["last_status"]} for s in sources],
        "last_refresh": refresh.latest_job(),
    }

@router.post("/sources/test", response_model=SourceTestOut)
def test_source(body: SourceIn):
    try:
        url, _ = normalize_source_url(body.url)
    except ValueError as e:
        raise HTTPException(400, str(e))

    before = datetime.now(timezone.utc)
    after = before - timedelta(days=7)           # a quick test, not your full timeframe
    try:
        result = fetch_from_site(url, after, before)
    except Exception as e:
        return {"ok": False, "status": "error", "message": f"Something went wrong testing this site ({e}).",
                "method": "none", "count": 0, "sample": []}

    status, reason = summarize_result(result)
    existing = db.get_source_by_url(url)
    if existing:
        db.mark_source_fetched(existing["id"], result.method, status, reason)
    return {
        "ok": status == "ok",
        "status": status,
        "message": f"Works: found {len(result.articles)} articles from the past 7 days." if status == "ok" else reason,
        "method": result.method,
        "count": len(result.articles),
        "sample": [a.headline for a in result.articles[:3]],
    }

app.include_router(router)
