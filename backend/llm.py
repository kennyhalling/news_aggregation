"""
The ONLY file that knows which LLM provider we use. Everything else (analyzer.py, refresh.py,
and later the agent) talks to the small LLMClient interface below.

Providers:
- Claude (cloud)      needs ANTHROPIC_API_KEY
- Ollama (local)      needs Ollama running on this machine and a model pulled, e.g.:
                            ollama pull llama3.2:3b

Choosing one (in backend/.env, or real environment variables):
    NEWS_APP_PROVIDER=ollama      # or "anthropic". If unset: Claude when a key exists, otherwise
                                # Ollama when it's running with the model installed, otherwise
                                # no AI (keyword matching only).
    NEWS_APP_OLLAMA_MODEL=llama3.2:3b
    NEWS_APP_OLLAMA_URL=http://localhost:11434
    NEWS_APP_OLLAMA_NUM_CTX=4096          # context window we ask Ollama for
    NEWS_APP_OLLAMA_ARTICLE_CHARS=3000    # how much article text a local model reads

Setup:
    pip install anthropic python-dotenv requests
    copy .env.example to .env (it is git-ignored)
"""
import os
import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

import anthropic
import requests
from dotenv import load_dotenv

import keystore

# Reads backend/.env into environment variables. It never overrides variables that are
# already set, so later Electron can pass settings in through the environment instead.
load_dotenv()

# Haiku is the fast, inexpensive Claude choice. Override with NEWS_APP_MODEL.
DEFAULT_MODEL = "claude-haiku-4-5-20251001"

DEFAULT_OLLAMA_MODEL = "llama3.2:3b"   # small and widely available; try others with compare_models.py
DEFAULT_OLLAMA_URL = "http://localhost:11434"


class LLMError(Exception):
    """Raised when the LLM provider can't be reached or rejects the request
    (bad key, model not installed, Ollama not running, rate limit...).
    
    The message is written for the user (no stack-trace jargon). 'kind' says what went wrong
    in a way code can act on, so the UI can show the right help:
        auth = the API key is wrong or lacks permission
        billing = the account has no credit left
        rate_limit = too many requests right now
        network = no internet / can't reach the service
        not_running = Ollama isn't running (or isn't installed)
        model_missing = the chosen model isn't available
        timeout = the model took too long (often means it's too big for the computer)
        other = anything else
    """

    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(message)
        self.kind = kind


class LLMClient(ABC):
    # How many characters of article text the analyzer should send. Local models read slowly
    # on ordinary laptops, so the local client overrides this with a smaller number.
    max_article_chars = 6000
    model = ""

    def __init__(self) -> None:
        # Running totals, so you can see what a refresh actually costs.
        self.input_tokens = 0
        self.output_tokens = 0

    @abstractmethod
    def complete(self, system: str, user: str, max_tokens: int = 500,
                json_schema: Optional[dict] = None) -> str:
        """Send one system prompt and one user message; return the model's text reply.

        `json_schema`, when given, describes the JSON the reply must have. Providers that can
        enforce it do (Ollama); others ignore it and rely on the instructions in the prompt."""

# claude option ---------------------------------------------------------------------

def explain_anthropic_error(e: anthropic.APIError) -> LLMError:
    """Turn the SDK's exceptions into an LLMError with a message a non-programmer can act on.
    Order matters: the specific classes must be checked before their parents (a timeout is a
    kind of connection error; every HTTP error is a kind of APIStatusError)
    """
    detail = str(e).lower()
    if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return LLMError("Claude didn't accept that API key. Check that you copied the whole key and that it hasn't been deleted in the Anthropic Console.",
                        "auth")
    if isinstance(e, anthropic.APIConnectionError):
        return LLMError("Couldn't reach Claude. Check your internet connection and try again.", "network")
    if isinstance(e, anthropic.RateLimitError):
        return LLMError("Claude is limiting requests right now. Wait a minute and try again.", "rate_limit")
    if isinstance(e, anthropic.NotFoundError):
        return LLMError("Claude doesn't recognize the chosen model name.", "model_missing")
    if "credit balance" in detail or "billing" in detail:
        return LLMError("Your Anthropic account is out of credit. Add credit under Plans & Billing in the Anthropic Console", "billing")
    return LLMError(f"Claude returned an error: {e}", "other")

class AnthropicClient(LLMClient):
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL) -> None:
        super().__init__()
        self.model = model
        # The SDK already retries transient failures (such as rate limits) a couple of times.
        self._client = anthropic.Anthropic(api_key=api_key, timeout=30.0, max_retries=2)

    def complete(self, system: str, user: str, max_tokens: int = 500, json_schema: Optional[dict] = None) -> str:
        # json_schema is deliberately unused: Claude follows the JSON instructions in the prompt.
        try:
            message = self._client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        except anthropic.APIError as e:  # base class for connection, auth, rate-limit errors...
            raise explain_anthropic_error(e) from e

        self.input_tokens += message.usage.input_tokens
        self.output_tokens += message.usage.output_tokens
        # The reply is a list of content blocks; we only want the text ones.
        return "".join(block.text for block in message.content if block.type == "text")


# ollama option --------------------------------------------------------------------------------------

class OllamaClient(LLMClient):
    """Talks to a local Ollama server through its native /api/chat endpoint."""

    def __init__(self, model: str = DEFAULT_OLLAMA_MODEL, base_url: str = DEFAULT_OLLAMA_URL, num_ctx: int = 4096, max_article_chars: int = 3000,
                keep_alive: str = "10m", timeout: float = 300.0) -> None:
        super().__init__()
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx
        self.max_article_chars = max_article_chars
        self.keep_alive = keep_alive   # how long Ollama keeps the model in memory between calls
        self.timeout = timeout         # generous: the first call has to load the model from disk
        self._send_think = True        # flips to False if this model rejects the 'think' option

    def _post_chat(self, body: dict) -> requests.Response:
        try:
            return requests.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout)
        except requests.ConnectionError as e:
            raise LLMError(f"Can't reach Ollama at {self.base_url}. Is it installed and running?", "not_running") from e
        except requests.Timeout as e:
            raise LLMError(f"Ollama took longer than {self.timeout:.0f}s to answer "
                        f"(model '{self.model}' may be too big for this machine).", "timeout") from e
        except requests.RequestException as e:
            raise LLMError(f"Ollama request failed: {e}") from e

    def complete(self, system: str, user: str, max_tokens: int = 500, json_schema: Optional[dict] = None) -> str:
        body: dict = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "keep_alive": self.keep_alive,
            # num_ctx is set explicitly because Ollama's default can silently be small, which
            # would cut off long prompts. temperature 0 keeps answers repeatable.
            "options": {"num_ctx": self.num_ctx, "num_predict": max_tokens, "temperature": 0},
        }
        if json_schema:
            body["format"] = json_schema   # Ollama then can only produce JSON matching the schema
        if self._send_think:
            body["think"] = False          # stops "thinking" models from spending the whole token
                                            #budget on hidden reasoning and answering nothing

        resp = self._post_chat(body)
        if resp.status_code == 400 and "think" in body and "think" in resp.text.lower():
            # This model doesn't support the think option; remember that and retry without it.
            self._send_think = False
            body.pop("think")
            resp = self._post_chat(body)

        if resp.status_code == 404:
            raise LLMError(f"Ollama doesn't have the model '{self.model}'. "
                        f"Install it with:  ollama pull {self.model}", "model_missing")
        if not resp.ok:
            raise LLMError(f"Ollama error {resp.status_code}: {resp.text[:200]}")

        data = resp.json()
        self.input_tokens += data.get("prompt_eval_count", 0)
        self.output_tokens += data.get("eval_count", 0)
        return (data.get("message") or {}).get("content", "")


def ollama_status(base_url: str = DEFAULT_OLLAMA_URL) -> tuple[bool, list[str]]:
    """(is Ollama running, names of installed models). Quick, and never raises."""
    try:
        resp = requests.get(f"{base_url.rstrip('/')}/api/tags", timeout=2)
        resp.raise_for_status()
        return True, [m["name"] for m in resp.json().get("models", [])]
    except (requests.RequestException, ValueError, KeyError):
        return False, []


def model_installed(installed: list[str], wanted: str) -> bool:
    """Ollama lists 'llama3.2:3b' or 'llama3.2:latest'; a bare 'llama3.2' means ':latest'."""
    wanted = wanted if ":" in wanted else f"{wanted}:latest"
    return wanted in installed

def ollama_base_url() -> str:
    return os.environ.get("NEWS_APP_OLLAMA_URL", DEFAULT_OLLAMA_URL)

def ollama_installed() -> bool:
    """Is the Ollama program on this computer? Check PATH first then the places its put by installers"""
    if shutil.which("ollama"):
        return True
    candidates = [Path("/usr/local/bin/ollama"), Path("/Applications/Ollama.app")]
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.append(Path(local_appdata) / "Programs" / "Ollama" / "ollama.exe")
    return any(p.exists() for p in candidates)

def ollama_state(model: str, base_url: str = DEFAULT_OLLAMA_URL) -> dict:
    """state is one of:
        not_installed = Ollama isn't on this computer -> offer download link
        not_running = installed, but server isn't up -> prompt to open Ollama
        model_missing = running, but 'model isn't downloaded -> offer to downlad the model
        ready = running with the model available
    """
    running, installed_models = ollama_status(base_url)
    if running:
        state = "ready" if model_installed(installed_models, model) else "model_missing"
    else:
        state = "not_running" if ollama_installed() else "not_installed"
    return {"state": state, "installed": running or ollama_installed(), "running": running, "model": model, "models": installed_models}


# ---------------------------------------------------------------- choosing a provider

def make_ollama_client(model: Optional[str] = None) -> OllamaClient:
    """Build an Ollama client from environment settings (or an explicit model name)."""
    return OllamaClient(
        model=model or os.environ.get("NEWS_APP_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
        base_url=os.environ.get("NEWS_APP_OLLAMA_URL", DEFAULT_OLLAMA_URL),
        num_ctx=int(os.environ.get("NEWS_APP_OLLAMA_NUM_CTX", "4096")),
        max_article_chars=int(os.environ.get("NEWS_APP_OLLAMA_ARTICLE_CHARS", "3000")),
    )

def make_anthropic_client(api_key: str, model: Optional[str] = None) -> AnthropicClient:
    return AnthropicClient(api_key=api_key, model=model or os.environ.get("NEWS_APP_MODEL", DEFAULT_MODEL))

def _saved_choice() -> tuple[str,str]:
    try:
        import db
        return db.get_setting("ai_provider"), db.get_setting("ollama_model")
    except Exception:
        return "unset", DEFAULT_OLLAMA_MODEL

def get_llm_client() -> Optional[LLMClient]:
    """Return a configured client, or None meaning "AI features are off" (callers fall back
    to keyword matching)."""
    provider, ollama_model = _saved_choice()
    if provider == "none":
        return None
    if provider == "ollama":
        return make_ollama_client(ollama_model)
    if provider == "anthropic":
        key = keystore.get_api_key()
        return make_anthropic_client(key) if key else None

    provider = os.environ.get("NEWS_APP_PROVIDER", "").strip().lower()
    api_key = os.environ.get("ANTHROPIC_API_KEY")

    if provider == "ollama":
        return make_ollama_client()  # if Ollama isn't running, the first call says so clearly
    if provider == "anthropic":
        if not api_key:
            return None
        return AnthropicClient(api_key=api_key, model=os.environ.get("NEWS_APP_MODEL", DEFAULT_MODEL))

    # No explicit choice: Claude if there's a key, otherwise a local model if one is ready.
    if api_key:
        return AnthropicClient(api_key=api_key, model=os.environ.get("NEWS_APP_MODEL", DEFAULT_MODEL))
    client = make_ollama_client()
    running, installed = ollama_status(client.base_url)
    if running and model_installed(installed, client.model):
        return client
    return None