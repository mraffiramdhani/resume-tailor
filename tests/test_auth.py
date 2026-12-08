"""Unit tests for the Claude Code (OAuth) and Google account (OAuth) providers.

Everything is faked at the httpx layer, so these run offline.
"""
import json
import time

import pytest

from tailor.llm import claude_code, gemini_oauth


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text or json.dumps(payload or {})

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.text)


# ---------------- Claude Code ----------------
@pytest.fixture
def claude_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    creds = {
        "claudeAiOauth": {
            "accessToken": "sk-ant-oat-OLD",
            "refreshToken": "refresh-1",
            "expiresAt": int(time.time() * 1000) - 60_000,  # expired -> forces refresh
            "scopes": ["user:inference"],
            "subscriptionType": "pro",
        }
    }
    (tmp_path / ".credentials.json").write_text(json.dumps(creds), encoding="utf-8")
    return tmp_path


def test_claude_refreshes_then_sends_identity_block(claude_home, monkeypatch):
    calls = []

    def fake_post(url, **kw):
        calls.append((url, kw))
        if url == claude_code.TOKEN_URL:
            assert kw["json"]["grant_type"] == "refresh_token"
            assert kw["json"]["client_id"] == claude_code.CLIENT_ID
            return FakeResponse(payload={"access_token": "sk-ant-oat-NEW", "refresh_token": "refresh-2",
                                         "expires_in": 3600})
        assert kw["headers"]["authorization"] == "Bearer sk-ant-oat-NEW"
        assert kw["headers"]["anthropic-beta"] == "oauth-2025-04-20"
        return FakeResponse(payload={"content": [{"type": "text", "text": '{"ok":true}'}]})

    monkeypatch.setattr(claude_code.httpx, "post", fake_post)
    llm = claude_code.ClaudeCodeLLM("claude-sonnet-4-6")
    out = llm.complete("You are a resume writer.", "hi")
    assert out == '{"ok":true}'

    # identity block is separate and first; our system prompt is its own block
    system = calls[-1][1]["json"]["system"]
    assert system[0]["text"] == claude_code.CODE_IDENTITY
    assert system[1]["text"] == "You are a resume writer."

    # refreshed tokens were written back for the CLI to keep using
    saved = json.loads((claude_home / ".credentials.json").read_text(encoding="utf-8"))["claudeAiOauth"]
    assert saved["accessToken"] == "sk-ant-oat-NEW"
    assert saved["refreshToken"] == "refresh-2"
    assert saved["expiresAt"] > time.time() * 1000
    assert saved["subscriptionType"] == "pro"          # untouched


def test_claude_retries_once_on_401(claude_home, monkeypatch):
    state = {"messages": 0, "refresh": 0}

    def fake_post(url, **kw):
        if url == claude_code.TOKEN_URL:
            state["refresh"] += 1
            return FakeResponse(payload={"access_token": f"tok-{state['refresh']}", "expires_in": 3600})
        state["messages"] += 1
        if state["messages"] == 1:
            return FakeResponse(status=401, text="unauthorized")
        return FakeResponse(payload={"content": [{"type": "text", "text": "OK"}]})

    monkeypatch.setattr(claude_code.httpx, "post", fake_post)
    assert claude_code.ClaudeCodeLLM().complete("s", "u") == "OK"
    assert state["refresh"] == 2  # initial expiry refresh + 401 retry


def test_claude_missing_credentials_message(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    with pytest.raises(RuntimeError, match="No Claude Code credentials"):
        claude_code.ClaudeCodeLLM().complete("s", "u")


# ---------------- Gemini (Google account) ----------------
@pytest.fixture
def google_home(tmp_path, monkeypatch):
    path = tmp_path / "gemini.json"
    monkeypatch.setenv("GEMINI_CREDS_FILE", str(path))
    path.write_text(json.dumps({
        "access_token": "ya29.valid",
        "refresh_token": "1//refresh",
        "expiry_date": int(time.time() * 1000) + 3_600_000,
    }), encoding="utf-8")
    return path


def test_gemini_onboards_project_and_parses_text(google_home, monkeypatch):
    posts = []

    def fake_post(url, **kw):
        posts.append((url, kw))
        assert kw["headers"]["Authorization"] == "Bearer ya29.valid"
        if url.endswith(":loadCodeAssist"):
            return FakeResponse(payload={"allowedTiers": [{"id": "free-tier", "isDefault": True,
                                                           "name": "Free"}]})
        if url.endswith(":onboardUser"):
            assert kw["json"]["tierId"] == "free-tier"
            return FakeResponse(payload={"done": True, "response": {"cloudaicompanionProject":
                                                                    {"id": "resume-tailor-123"}}})
        if url.endswith(":generateContent"):
            body = kw["json"]
            assert body["project"] == "resume-tailor-123"
            assert body["request"]["systemInstruction"]["parts"][0]["text"] == "Be terse."
            assert body["request"]["generationConfig"]["responseMimeType"] == "application/json"
            return FakeResponse(payload={"response": {"candidates": [
                {"content": {"parts": [{"text": '{"a": 1}'}]}}]}})
        raise AssertionError(url)

    monkeypatch.setattr(gemini_oauth.httpx, "post", fake_post)
    out = gemini_oauth.GeminiOAuthLLM("gemini-2.5-pro").complete("Be terse.", "hi", json_mode=True)
    assert out == '{"a": 1}'
    assert all(u.startswith(gemini_oauth.CODE_ASSIST) for u, _ in posts)
    # project id cached for next run
    assert json.loads(google_home.read_text(encoding="utf-8"))["project_id"] == "resume-tailor-123"


def test_gemini_refreshes_expired_token(tmp_path, monkeypatch):
    path = tmp_path / "gemini.json"
    monkeypatch.setenv("GEMINI_CREDS_FILE", str(path))
    path.write_text(json.dumps({"access_token": "old", "refresh_token": "1//r",
                                "expiry_date": int(time.time() * 1000) - 1000}), encoding="utf-8")

    def fake_post(url, **kw):
        if url == gemini_oauth.TOKEN_URL:
            assert kw["data"]["grant_type"] == "refresh_token"
            assert kw["data"]["client_id"] == gemini_oauth.CLIENT_ID
            return FakeResponse(payload={"access_token": "fresh", "expires_in": 3600})
        if url.endswith(":loadCodeAssist"):
            return FakeResponse(payload={"cloudaicompanionProject": "proj-9"})
        return FakeResponse(payload={"response": {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}})

    monkeypatch.setattr(gemini_oauth.httpx, "post", fake_post)
    assert gemini_oauth.GeminiOAuthLLM().complete("s", "u") == "ok"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["access_token"] == "fresh"
    assert saved["project_id"] == "proj-9"


def test_login_url_has_pkce_and_scopes(monkeypatch):
    seen = {}
    monkeypatch.setattr(gemini_oauth.webbrowser, "open", lambda u: seen.setdefault("url", u))
    monkeypatch.setattr(gemini_oauth, "HTTPServer", lambda *a, **k: _Fail())
    monkeypatch.setattr(gemini_oauth, "LOGIN_TIMEOUT", 0.3)
    with pytest.raises(RuntimeError):
        gemini_oauth.login(log=lambda *a: None)
    url = seen["url"]
    for bit in ("client_id=", "code_challenge_method=S256", "access_type=offline",
                "https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fcloud-platform", "state="):
        assert bit in url


class _Fail:
    def handle_request(self):
        time.sleep(1)  # no browser callback arrives; login() must time out cleanly

    def server_close(self):
        pass
