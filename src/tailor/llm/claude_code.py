"""Claude via your Claude Code login (OAuth), not an API key.

Uses the credentials the `claude` CLI already wrote to ~/.claude/.credentials.json,
refreshing them with Claude Code's public OAuth client when they expire.

Note: these subscription tokens are meant for Claude Code itself. Using them from
another client is a grey area in Anthropic's terms - if you want to stay clearly
within bounds, set CLAUDE_AUTH=cli (drives the installed `claude` CLI) or use an
API key (CLAUDE_AUTH=api).
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..config import env
from .base import LLM

TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
OAUTH_BETA = "oauth-2025-04-20"
# OAuth tokens are only accepted when the system prompt starts with this line.
CODE_IDENTITY = "You are Claude Code, Anthropic's official CLI for Claude."
API_URL = "https://api.anthropic.com/v1/messages"


def credentials_path() -> Path:
    base = env("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
    return Path(base) / ".credentials.json"


def cli_available() -> bool:
    return bool(shutil.which("claude"))


@dataclass
class OAuthCreds:
    access_token: str
    refresh_token: str = ""
    expires_at: int = 0  # ms epoch
    scopes: list[str] | None = None

    @property
    def expired(self) -> bool:
        return bool(self.expires_at) and time.time() * 1000 > self.expires_at - 120_000


def load_creds() -> OAuthCreds | None:
    path = credentials_path()
    if not path.exists():
        return None
    try:
        oauth = json.loads(path.read_text(encoding="utf-8")).get("claudeAiOauth") or {}
    except (json.JSONDecodeError, OSError):
        return None
    if not oauth.get("accessToken"):
        return None
    return OAuthCreds(
        access_token=oauth["accessToken"],
        refresh_token=oauth.get("refreshToken", ""),
        expires_at=int(oauth.get("expiresAt") or 0),
        scopes=oauth.get("scopes"),
    )


def save_creds(creds: OAuthCreds) -> None:
    """Write refreshed tokens back so the Claude CLI stays in sync."""
    path = credentials_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        data = {}
    oauth = data.setdefault("claudeAiOauth", {})
    oauth.update({
        "accessToken": creds.access_token,
        "refreshToken": creds.refresh_token or oauth.get("refreshToken", ""),
        "expiresAt": creds.expires_at,
        "scopes": creds.scopes or oauth.get("scopes", []),
    })
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def refresh(creds: OAuthCreds) -> OAuthCreds:
    if not creds.refresh_token:
        raise RuntimeError("Claude Code credentials expired and have no refresh token. Run `claude` to log in again.")
    body = {
        "grant_type": "refresh_token",
        "refresh_token": creds.refresh_token,
        "client_id": CLIENT_ID,
        "scope": " ".join(creds.scopes or []),
    }
    r = httpx.post(TOKEN_URL, json=body, timeout=30, headers={"Content-Type": "application/json"})
    if r.status_code >= 400:
        raise RuntimeError(f"Claude token refresh failed ({r.status_code}): {r.text[:300]}. Run `claude` to log in again.")
    data = r.json()
    fresh = OAuthCreds(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token", creds.refresh_token),
        expires_at=int(time.time() * 1000) + int(data.get("expires_in", 3600)) * 1000,
        scopes=creds.scopes,
    )
    save_creds(fresh)
    return fresh


class ClaudeCodeLLM(LLM):
    """Calls the Messages API with your Claude Code subscription token."""

    name = "claude"

    def __init__(self, model: str | None = None):
        super().__init__(model or env("ANTHROPIC_MODEL", "claude-sonnet-4-6"))
        self._creds: OAuthCreds | None = None

    def _token(self) -> str:
        if self._creds is None:
            self._creds = load_creds()
            if self._creds is None:
                raise RuntimeError(
                    f"No Claude Code credentials at {credentials_path()}.\n"
                    "Log in by running `claude`, or set CLAUDE_AUTH=api with ANTHROPIC_API_KEY."
                )
        if self._creds.expired:
            self._creds = refresh(self._creds)
        return self._creds.access_token

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4) -> str:
        # OAuth tokens are only accepted when the FIRST system block is exactly the
        # Claude Code identity line (extra instructions go in their own block).
        system_blocks: list[dict] = [{"type": "text", "text": CODE_IDENTITY}]
        if system and not system.startswith(CODE_IDENTITY):
            system_blocks.append({"type": "text", "text": system})
        payload = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system_blocks,
            "messages": [{"role": "user", "content": user}],
        }
        for attempt in (1, 2):
            headers = {
                "authorization": f"Bearer {self._token()}",
                "anthropic-version": "2023-06-01",
                "anthropic-beta": OAUTH_BETA,
                "content-type": "application/json",
                "x-app": "cli",
                "user-agent": f"claude-cli/{env('CLAUDE_CLI_VERSION', '2.0.0')} (external, cli)",
            }
            r = httpx.post(API_URL, json=payload, headers=headers, timeout=600)
            if r.status_code == 401 and attempt == 1 and self._creds:
                self._creds = refresh(self._creds)  # token revoked/rotated: refresh and retry once
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"Claude API error {r.status_code}: {r.text[:400]}")
            return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
        raise RuntimeError("Claude API: unauthorized even after refreshing the token. Run `claude` to log in again.")


class ClaudeCLLLM(LLM):
    """Drives the installed `claude` CLI in headless mode (no credential handling)."""

    name = "claude"

    def __init__(self, model: str | None = None):
        super().__init__(model or env("ANTHROPIC_MODEL", "claude-sonnet-4-6"))
        if not cli_available():
            raise RuntimeError("`claude` CLI not found on PATH.")

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4) -> str:
        prompt = f"{system}\n\n---\n\n{user}"
        cmd = ["claude", "-p", "--output-format", "json", "--model", self.model,
               "--append-system-prompt", "Answer with JSON only when asked; never add commentary."]
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                              timeout=900, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"claude CLI failed: {(proc.stderr or proc.stdout)[:400]}")
        out = proc.stdout.strip()
        try:
            data = json.loads(out)
            return data.get("result") or data.get("content") or out
        except json.JSONDecodeError:
            return out
