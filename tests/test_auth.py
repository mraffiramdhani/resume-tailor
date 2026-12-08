"""Unit tests for the Claude Code (OAuth) provider.

Everything is faked at the httpx layer, so these run offline.
"""
import json
import time

import pytest

from tailor.llm import claude_code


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

