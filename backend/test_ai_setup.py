"""
Tests for the AI setup backend: stored settings, the API-key vault, provider selection, error
messages, and the /ai/* endpoints.

Run from the backend folder:
    python -m unittest test_ai_setup -v

Nothing here touches the internet, your real database, or your real credential store:
- the database lives in a temporary folder
- keyring is replaced by an in-memory stand-in
- Claude is replaced by a fake client, and Ollama by a tiny fake HTTP server
"""
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
import requests


import anthropic
import httpx
import keyring
from fastapi.testclient import TestClient
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

import ai_check
import api
import db
import keystore
import llm
from site_fetching import Article
from summaries import plain_summary
import ollama_pull
from site_fetching import SiteResult, Article, summarize_result
import refresh

# llm.py loads backend/.env when imported. Make sure a real key in there can't leak into tests.
for _name in ("ANTHROPIC_API_KEY", "NEWS_APP_PROVIDER", "NEWS_APP_OLLAMA_URL"):
    os.environ.pop(_name, None)


class MemoryKeyring(KeyringBackend):
    """A keyring that keeps passwords in a dict instead of the Windows Credential Manager."""
    priority = 1

    def __init__(self):
        self.store = {}

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def get_password(self, service, username):
        return self.store.get((service, username))

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            raise PasswordDeleteError("not found")
        del self.store[(service, username)]


class FakeOllama:
    """Pretends to be an Ollama server. Models in `installed` work; any other model gets a 404."""

    def __init__(self, installed=("llama3.2:3b",)):
        self.installed = list(installed)
        self.chat_calls = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):   # keep test output quiet
                pass

            def _send(self, status, payload):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/tags":
                    self._send(200, {"models": [{"name": m} for m in owner.installed]})
                else:
                    self._send(404, {})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                request = json.loads(self.rfile.read(length))
                if request["model"] not in owner.installed:
                    return self._send(404, {"error": "model not found"})
                owner.chat_calls += 1
                reply = {"matched_topics": ["Semiconductors"],
                        "summary": "A chipmaker has started building a new factory."}
                self._send(200, {"message": {"content": json.dumps(reply)},
                                "prompt_eval_count": 50, "eval_count": 20})

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class FakeClaude(llm.LLMClient):
    """Stands in for AnthropicClient. Records which key it was built with."""
    model = "fake-claude"

    def __init__(self, key):
        super().__init__()
        self.key = key

    def complete(self, system, user, max_tokens=500, json_schema=None):
        return json.dumps({"matched_topics": ["Semiconductors"],
                        "summary": "A chipmaker began building a new plant."})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patches = [
            mock.patch.object(db, "DATA_DIR", Path(self.tmp.name)),
            mock.patch.object(db, "DB_PATH", Path(self.tmp.name) / "news.db"),
            mock.patch.object(api, "APP_TOKEN", None),
            mock.patch.dict(os.environ, {}, clear=False),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        for name in ("ANTHROPIC_API_KEY", "NEWS_APP_PROVIDER", "NEWS_APP_OLLAMA_URL"):
            os.environ.pop(name, None)

        self.keyring = MemoryKeyring()
        self._old_keyring = keyring.get_keyring()
        keyring.set_keyring(self.keyring)
        self.addCleanup(keyring.set_keyring, self._old_keyring)

        db.init_db()
        self.client = TestClient(api.app)

class TestSourceEndpoints(Base):
    def test_source_test_reports_reason_and_does_not_add_the_source(self):
        fake = SiteResult(source="x.com", method="none", problem="paywalled")
        with mock.patch("api.fetch_from_site", return_value=fake):
            r = self.client.post("/sources/test", json={"url": "x.com"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "paywalled")
        self.assertEqual(self.client.get("/sources").json(), [])

    def test_source_test_saves_the_reason_for_an_existing_source(self):
        self.client.post("/sources", json={"url": "x.com"})
        fake = SiteResult(source="x.com", method="none", problem="blocked")
        with mock.patch("api.fetch_from_site", return_value=fake):
            self.client.post("/sources/test", json={"url": "x.com"})
        source = self.client.get("/sources").json()[0]
        self.assertEqual(source["last_status"], "blocked")
        self.assertIn("blocks", source["last_error"])

    def test_recommended_sources_are_served(self):
        r = self.client.get("/sources/recommended")
        self.assertEqual(r.status_code, 200)
        self.assertGreaterEqual(len(r.json()), 15)
        self.assertTrue(all(e["url"].startswith("https://") for e in r.json()))

class TestStoredSettings(Base):
    def test_defaults_for_a_new_install(self):
        self.assertEqual(db.get_setting("ai_provider"), "unset")
        self.assertEqual(db.get_setting("onboarding_completed"), "0")

    def test_unknown_key_and_bad_provider_are_rejected(self):
        with self.assertRaises(KeyError):
            db.set_setting("not_a_setting", "x")
        with self.assertRaises(ValueError):
            db.set_setting("ai_provider", "gpt")

    def test_existing_settings_endpoint_unchanged(self):
        self.assertEqual(self.client.get("/settings").json(), {"days_back": 7, "max_stories": 20})
        r = self.client.put("/settings", json={"days_back": 3, "max_stories": 10})
        self.assertEqual(r.json(), {"days_back": 3, "max_stories": 10})

    def test_old_database_without_new_setting_rows_still_works(self):
        with db.get_conn() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'ai_provider'")
        self.assertEqual(db.get_setting("ai_provider"), "unset")   # falls back to the default

    def test_ai_model_column_added_to_an_old_database(self):
        with db.get_conn() as conn:
            conn.execute("ALTER TABLE articles DROP COLUMN ai_model")
        db.init_db()   # the migration should put it back
        with db.get_conn() as conn:
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(articles)")}
        self.assertIn("ai_model", columns)

    def test_ai_result_records_which_model_wrote_it(self):
        article = Article(url="https://example.com/a", headline="H", source="example.com",
                        published=datetime.now(timezone.utc))
        db.upsert_articles([article])
        with db.get_conn() as conn:
            article_id = conn.execute("SELECT id FROM articles").fetchone()["id"]
        db.save_ai_result(article_id, "Summary.", [], "key", model="llama3.2:3b")
        with db.get_conn() as conn:
            row = conn.execute("SELECT ai_model, ai_summary FROM articles").fetchone()
        self.assertEqual((row["ai_model"], row["ai_summary"]), ("llama3.2:3b", "Summary."))


class TestKeyStore(Base):
    def test_clean_key_strips_paste_whitespace(self):
        self.assertEqual(keystore.clean_key("  sk-ant-abc\n"), "sk-ant-abc")

    def test_bad_keys_rejected(self):
        for bad in ("", "   ", "sk-ant abc", "sk-ant-\nabc", "x" * 301):
            with self.assertRaises(ValueError, msg=repr(bad)):
                keystore.clean_key(bad)

    def test_save_read_delete(self):
        self.assertFalse(keystore.has_api_key())
        keystore.set_api_key(" sk-ant-123 \n")
        self.assertEqual(keystore.get_api_key(), "sk-ant-123")
        self.assertEqual(keystore.key_source(), "saved")
        keystore.delete_api_key()
        self.assertFalse(keystore.has_api_key())
        keystore.delete_api_key()   # deleting again is fine

    def test_saved_key_beats_environment_key(self):
        os.environ["ANTHROPIC_API_KEY"] = "env-key"
        self.assertEqual(keystore.key_source(), "environment")
        keystore.set_api_key("saved-key")
        self.assertEqual(keystore.get_api_key(), "saved-key")

    def test_each_profile_has_its_own_key(self):
        with mock.patch.dict(os.environ, {"NEWS_APP_PROFILE": "alice"}):
            keystore.set_api_key("sk-ant-alice")
        with mock.patch.dict(os.environ, {"NEWS_APP_PROFILE": "bob"}):
            self.assertFalse(keystore.has_api_key())          # bob can't see alice's key
            keystore.set_api_key("sk-ant-bob")
            keystore.delete_api_key()                         # deleting bob's key...
        with mock.patch.dict(os.environ, {"NEWS_APP_PROFILE": "alice"}):
            self.assertEqual(keystore.get_api_key(), "sk-ant-alice")   # ...leaves alice's alone
        self.assertFalse(keystore.has_api_key())              # no profile: the original slot is empty


class TestProviderSelection(Base):
    def test_none_means_no_ai_even_if_a_key_exists(self):
        keystore.set_api_key("sk-ant-123")
        os.environ["ANTHROPIC_API_KEY"] = "env-key"
        db.set_setting("ai_provider", "none")
        self.assertIsNone(llm.get_llm_client())

    def test_anthropic_uses_the_saved_key(self):
        keystore.set_api_key("sk-ant-123")
        db.set_setting("ai_provider", "anthropic")
        client = llm.get_llm_client()
        self.assertIsInstance(client, llm.AnthropicClient)
        self.assertEqual(client._client.api_key, "sk-ant-123")

    def test_anthropic_without_a_key_turns_ai_off(self):
        db.set_setting("ai_provider", "anthropic")
        self.assertIsNone(llm.get_llm_client())

    def test_ollama_uses_the_saved_model(self):
        db.set_setting("ai_provider", "ollama")
        db.set_setting("ollama_model", "qwen3:4b")
        client = llm.get_llm_client()
        self.assertIsInstance(client, llm.OllamaClient)
        self.assertEqual(client.model, "qwen3:4b")

    def test_unset_still_follows_env_for_development(self):
        os.environ["ANTHROPIC_API_KEY"] = "env-key"
        client = llm.get_llm_client()
        self.assertIsInstance(client, llm.AnthropicClient)

    def test_saved_choice_wins_over_env_provider(self):
        os.environ["NEWS_APP_PROVIDER"] = "ollama"
        db.set_setting("ai_provider", "none")
        self.assertIsNone(llm.get_llm_client())

    def test_unreadable_database_counts_as_unset(self):
        with mock.patch.object(db, "DB_PATH", Path(self.tmp.name) / "missing" / "x.db"):
            self.assertEqual(llm._saved_choice()[0], "unset")


class TestClaudeErrorMessages(unittest.TestCase):
    @staticmethod
    def _response(status):
        return httpx.Response(status, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))

    def _status_error(self, cls, status, message="boom"):
        return cls(message, response=self._response(status), body=None)

    def test_each_failure_gets_its_own_kind(self):
        request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        cases = [
            (self._status_error(anthropic.AuthenticationError, 401), "auth"),
            (self._status_error(anthropic.PermissionDeniedError, 403), "auth"),
            (self._status_error(anthropic.RateLimitError, 429), "rate_limit"),
            (self._status_error(anthropic.NotFoundError, 404), "model_missing"),
            (anthropic.APIConnectionError(request=request), "network"),
            (anthropic.APITimeoutError(request=request), "network"),
            (self._status_error(anthropic.BadRequestError, 400,
                                "Your credit balance is too low to access the API"), "billing"),
            (self._status_error(anthropic.BadRequestError, 400, "something else"), "other"),
        ]
        for error, kind in cases:
            with self.subTest(error=type(error).__name__, kind=kind):
                self.assertEqual(llm.explain_anthropic_error(error).kind, kind)

    def test_messages_are_plain_language(self):
        err = llm.explain_anthropic_error(self._status_error(anthropic.AuthenticationError, 401))
        self.assertIn("API key", str(err))
        self.assertNotIn("401", str(err))


class TestAIEndpoints(Base):
    def test_fresh_install_state(self):
        config = self.client.get("/ai/config").json()
        self.assertEqual(config["provider"], "unset")
        self.assertFalse(config["has_api_key"])
        self.assertEqual(self.client.get("/onboarding").json(), {"completed": False})

    def test_saving_a_key_never_echoes_it(self):
        secret = "sk-ant-SECRET-VALUE-123"
        r = self.client.put("/ai/key", json={"api_key": f"  {secret}\n"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(secret, r.text)
        self.assertNotIn(secret, self.client.get("/ai/config").text)
        self.assertTrue(r.json()["has_api_key"])
        self.assertEqual(self.keyring.store[(keystore.SERVICE, keystore.ACCOUNT)], secret)   # stripped

    def test_bad_keys_are_400_and_not_echoed(self):
        for bad in ("two words", "", "x" * 400):
            r = self.client.put("/ai/key", json={"api_key": bad})
            self.assertEqual(r.status_code, 400, bad[:20])
            if bad.strip():
                self.assertNotIn(bad, r.text)

    def test_delete_key(self):
        self.client.put("/ai/key", json={"api_key": "sk-ant-1"})
        self.assertFalse(self.client.delete("/ai/key").json()["has_api_key"])

    def test_cannot_choose_claude_without_a_key(self):
        r = self.client.put("/ai/config", json={"provider": "anthropic"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(db.get_setting("ai_provider"), "unset")

    def test_choose_each_provider(self):
        self.client.put("/ai/key", json={"api_key": "sk-ant-1"})
        for provider in ("anthropic", "ollama", "none"):
            r = self.client.put("/ai/config", json={"provider": provider})
            self.assertEqual(r.json()["provider"], provider)
        r = self.client.put("/ai/config", json={"provider": "ollama", "ollama_model": "gemma3:4b"})
        self.assertEqual(r.json()["ollama_model"], "gemma3:4b")

    def test_invalid_choices_rejected(self):
        self.assertEqual(self.client.put("/ai/config", json={"provider": "unset"}).status_code, 422)
        self.assertEqual(self.client.put("/ai/config", json={"provider": "gpt"}).status_code, 422)
        bad_model = {"provider": "ollama", "ollama_model": "x; rm -rf /"}
        self.assertEqual(self.client.put("/ai/config", json=bad_model).status_code, 422)

    def test_onboarding_flag(self):
        self.assertTrue(self.client.put("/onboarding", json={"completed": True}).json()["completed"])
        self.assertTrue(self.client.get("/onboarding").json()["completed"])

    def test_token_still_protects_new_endpoints(self):
        with mock.patch.object(api, "APP_TOKEN", "abc"):
            self.assertEqual(self.client.get("/ai/config").status_code, 401)
            self.assertEqual(self.client.get("/ai/config", headers={"X-App-Token": "abc"}).status_code, 200)

    # ---- /ai/test for Claude (the Claude client is faked; no network)

    def test_claude_test_uses_pasted_key_and_saves_nothing(self):
        built = []
        def fake_make(key, model=None):
            built.append(key)
            return FakeClaude(key)
        with mock.patch.object(llm, "make_anthropic_client", fake_make):
            r = self.client.post("/ai/test", json={"provider": "anthropic", "api_key": " sk-ant-new \n"})
        body = r.json()
        self.assertTrue(body["ok"], body)
        self.assertEqual(built, ["sk-ant-new"])
        self.assertIn("chipmaker", body["summary"])
        self.assertFalse(keystore.has_api_key())   # testing must not save the key

    def test_claude_test_falls_back_to_the_saved_key(self):
        keystore.set_api_key("sk-ant-saved")
        built = []
        with mock.patch.object(llm, "make_anthropic_client", lambda k, m=None: built.append(k) or FakeClaude(k)):
            self.assertTrue(self.client.post("/ai/test", json={"provider": "anthropic"}).json()["ok"])
        self.assertEqual(built, ["sk-ant-saved"])

    def test_claude_test_without_any_key_is_400(self):
        self.assertEqual(self.client.post("/ai/test", json={"provider": "anthropic"}).status_code, 400)

    def test_claude_failure_is_a_normal_answer_with_a_kind(self):
        class Rejecting(FakeClaude):
            def complete(self, *a, **k):
                raise llm.LLMError("Claude didn't accept that API key.", "auth")
        with mock.patch.object(llm, "make_anthropic_client", lambda k, m=None: Rejecting(k)):
            r = self.client.post("/ai/test", json={"provider": "anthropic", "api_key": "sk-ant-bad"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["kind"], "auth")
        self.assertFalse(r.json()["ok"])

    def test_unusable_model_reply_is_reported(self):
        class Rambling(FakeClaude):
            def complete(self, *a, **k):
                return "I would be happy to help with that!"
        with mock.patch.object(llm, "make_anthropic_client", lambda k, m=None: Rambling(k)):
            body = self.client.post("/ai/test", json={"provider": "anthropic", "api_key": "k"}).json()
        self.assertEqual((body["ok"], body["kind"]), (False, "bad_reply"))

    def test_diagnostics_never_contains_the_key(self):
        self.client.put("/ai/key", json={"api_key": "sk-ant-SECRET-123"})
        r = self.client.get("/diagnostics")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("SECRET", r.text)
        self.assertTrue(r.json()["ai"]["has_api_key"])


class TestOllamaEndpoints(Base):
    def setUp(self):
        super().setUp()
        self.fake = FakeOllama()
        self.addCleanup(self.fake.stop)
        os.environ["NEWS_APP_OLLAMA_URL"] = self.fake.url

    def test_ready(self):
        state = self.client.get("/ai/ollama").json()
        self.assertEqual(state["state"], "ready")
        self.assertEqual(state["models"], ["llama3.2:3b"])

    def test_model_missing(self):
        self.assertEqual(self.client.get("/ai/ollama", params={"model": "qwen3:4b"}).json()["state"],
                        "model_missing")

    def test_not_running_versus_not_installed(self):
        self.fake.stop()   # server goes away
        with mock.patch.object(llm, "ollama_installed", return_value=True):
            self.assertEqual(self.client.get("/ai/ollama").json()["state"], "not_running")
        with mock.patch.object(llm, "ollama_installed", return_value=False):
            self.assertEqual(self.client.get("/ai/ollama").json()["state"], "not_installed")

    def test_working_model_passes_and_is_timed_after_warmup(self):
        body = self.client.post("/ai/test", json={"provider": "ollama"}).json()
        self.assertTrue(body["ok"], body)
        self.assertEqual(self.fake.chat_calls, 2)   # one warm-up call, one timed call
        self.assertIsNotNone(body["seconds"])
        self.assertIsNotNone(body["estimate_minutes"])

    def test_missing_model_is_explained(self):
        body = self.client.post("/ai/test", json={"provider": "ollama", "ollama_model": "qwen3:4b"}).json()
        self.assertEqual((body["ok"], body["kind"]), (False, "model_missing"))
        self.assertIn("ollama pull qwen3:4b", body["message"])

    def test_test_endpoint_distinguishes_not_installed(self):
        self.fake.stop()
        with mock.patch.object(llm, "ollama_installed", return_value=False):
            body = self.client.post("/ai/test", json={"provider": "ollama"}).json()
        self.assertEqual(body["kind"], "not_installed")
        with mock.patch.object(llm, "ollama_installed", return_value=True):
            body = self.client.post("/ai/test", json={"provider": "ollama"}).json()
        self.assertEqual(body["kind"], "not_running")

    def test_installed_check_looks_in_the_windows_location(self):
        with tempfile.TemporaryDirectory() as local:
            exe = Path(local) / "Programs" / "Ollama" / "ollama.exe"
            exe.parent.mkdir(parents=True)
            exe.write_text("")
            with mock.patch("shutil.which", return_value=None), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
                self.assertTrue(llm.ollama_installed())
            exe.unlink()
            with mock.patch("shutil.which", return_value=None), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": local}), \
                mock.patch.object(Path, "exists", lambda self: False):
                self.assertFalse(llm.ollama_installed())


class TestPlainSummary(unittest.TestCase):
    def test_strips_wordpress_footer(self):
        text = "Hackers broke into a bank. They took data. The post Bank hacked appeared first on Example.com."
        self.assertEqual(plain_summary(text), "Hackers broke into a bank. They took data.")

    def test_strips_html(self):
        text = "<p>Researchers found a flaw in the router firmware that lets attackers take control remotely.</p><p>More.</p>"
        self.assertEqual(
            plain_summary(text),
            "Researchers found a flaw in the router firmware that lets attackers take control remotely.",
        )

    def test_does_not_split_on_abbreviation(self):
        text = "U.S. officials said the outage affected millions of customers across several states on Monday. Repairs continue."
        self.assertTrue(plain_summary(text).endswith("on Monday."))

    def test_empty(self):
        self.assertEqual(plain_summary(""), "")
        self.assertEqual(plain_summary(None), "")

    def test_long_text_is_cut_at_a_word(self):
        out = plain_summary("word " * 200)
        self.assertLessEqual(len(out), 241)
        self.assertTrue(out.endswith("…"))

class TestOllamaPull(unittest.TestCase):
    def setUp(self):
        ollama_pull._reset()

    def _fake(self, lines):
        fake = mock.Mock(ok=True)
        fake.iter_lines.return_value = lines
        return fake

    def test_progress_then_done(self):
        lines = [b'{"status":"pulling manifest"}',
                b'{"status":"pulling abc","total":200,"completed":50}',
                b'{"status":"success"}']
        with mock.patch("ollama_pull.requests.post", return_value=self._fake(lines)):
            ollama_pull._run("llama3.2:3b")
        snap = ollama_pull.snapshot()
        self.assertEqual(snap["status"], "done")
        self.assertEqual(snap["percent"], 100)

    def test_ollama_not_running(self):
        with mock.patch("ollama_pull.requests.post", side_effect=requests.ConnectionError()):
            ollama_pull._run("llama3.2:3b")
        snap = ollama_pull.snapshot()
        self.assertEqual(snap["status"], "failed")
        self.assertIn("isn't running", snap["error"])

    def test_error_line_in_stream_fails_the_job(self):
        lines = [b'{"error":"pull model manifest: file does not exist"}']
        with mock.patch("ollama_pull.requests.post", return_value=self._fake(lines)):
            ollama_pull._run("nope")
        self.assertIn("file does not exist", ollama_pull.snapshot()["error"])

    def test_second_start_is_refused_while_running(self):
        with mock.patch("ollama_pull.threading.Thread"):
            self.assertTrue(ollama_pull.start("m"))
            self.assertFalse(ollama_pull.start("m"))

class TestCatalog(unittest.TestCase):
    def setUp(self):
        self.entries = json.loads((Path(__file__).parent / "recommended_sources.json").read_text("utf-8"))

    def test_every_entry_is_complete(self):
        for e in self.entries:
            self.assertIn(e["category"], {"cybersecurity", "tech", "science", "world"})
            self.assertTrue(e["description"].strip(), f"{e['name']} has no description")
            self.assertTrue(e["last_verified"])

    def test_has_enough_cybersecurity_sources(self):
        self.assertGreaterEqual(sum(1 for e in self.entries if e["category"] == "cybersecurity"), 15)


class TestSummarizeResult(unittest.TestCase):
    def test_each_problem_has_its_own_status_and_reason(self):
        for problem, word in [("paywalled", "subscription"), ("blocked", "blocks"),
                            ("robots", "robots.txt"), ("unreachable", "connect")]:
            status, reason = summarize_result(SiteResult(source="x", method="none", problem=problem))
            self.assertEqual(status, problem)
            self.assertIn(word, reason)

    def test_http_error_reports_the_code(self):
        status, reason = summarize_result(SiteResult(source="x", method="none", problem="http_500"))
        self.assertEqual(status, "error")
        self.assertIn("500", reason)

    def test_ok_has_no_reason(self):
        a = Article(url="u", headline="h", source="s", published=datetime.now(timezone.utc))
        self.assertEqual(summarize_result(SiteResult(source="s", method="rss", articles=[a])), ("ok", None))

    def test_no_feed_vs_quiet(self):
        self.assertEqual(summarize_result(SiteResult(source="s", method="none"))[0], "no_feed")
        self.assertEqual(summarize_result(SiteResult(source="s", method="rss"))[0], "quiet")

class TestFetchOne(unittest.TestCase):
    def test_crash_is_returned_not_raised(self):
        with mock.patch("refresh.fetch_from_site", side_effect=RuntimeError("boom")):
            src, result, err = refresh._fetch_one({"url": "https://x.com/", "name": "x.com"}, datetime.now(timezone.utc), datetime.now(timezone.utc))
        self.assertIsNone(result)
        self.assertIn("boom", str(err))

if __name__ == "__main__":
    unittest.main()
