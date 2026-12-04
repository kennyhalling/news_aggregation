import json
import threading

import requests

import llm

_lock = threading.Lock()
_state = {"running": False, "model": None, "status": "idle", "percent": None, "error": None}


def _reset():
    with _lock:
        _state.update(running=False, model=None, status="idle", percent=None, error=None)


def snapshot() -> dict:
    with _lock:
        return dict(_state)


def start(model: str) -> bool:
    """Start a pull in the background. Returns False if one is already running."""
    with _lock:
        if _state["running"]:
            return False
        _state.update(running=True, model=model, status="starting", percent=None, error=None)
    threading.Thread(target=_run, args=(model,), daemon=True).start()
    return True


def _friendly(e: Exception) -> str:
    if isinstance(e, requests.ConnectionError):
        return "Ollama isn't running. Start it, then try again."
    if isinstance(e, requests.Timeout):
        return "Ollama stopped responding. Try again."
    return str(e)


def _run(model: str) -> None:
    try:
        resp = requests.post(
            f"{llm.ollama_base_url()}/api/pull",
            json={"model": model, "stream": True},
            stream=True,
            timeout=(5, 120),   # 5s to connect, 120s allowed between progress lines
        )
        if not resp.ok:
            raise RuntimeError(f"Ollama answered with status {resp.status_code}.")
        for line in resp.iter_lines():
            if not line:
                continue
            msg = json.loads(line)
            if msg.get("error"):
                raise RuntimeError(msg["error"])
            total, done = msg.get("total"), msg.get("completed")
            with _lock:
                _state["status"] = msg.get("status", "")
                if total and done is not None:
                    _state["percent"] = round(done * 100 / total)
        with _lock:
            _state.update(running=False, status="done", percent=100)
    except Exception as e:
        with _lock:
            _state.update(running=False, status="failed", error=_friendly(e))