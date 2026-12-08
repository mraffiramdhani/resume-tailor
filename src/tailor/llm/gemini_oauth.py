"""Gemini via your Google account (OAuth), not an API key.

Reuses Gemini CLI credentials (~/.gemini/oauth_creds.json) when present, or the
credentials saved by `tailor login gemini`. Requests go to the Cloud Code Assist
endpoint that Gemini CLI itself uses, so a plain Google account (free tier included)
is enough - no GCP project or API key needed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..config import env
from .base import LLM

# Public installed-app client used by the open-source Gemini CLI.
CLIENT_ID = ""
CLIENT_SECRET = ""
SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CODE_ASSIST = "https://cloudcode-pa.googleapis.com/v1internal"
REDIRECT_PORT = 8085
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/oauth2callback"
LOGIN_TIMEOUT = 300


def creds_file() -> Path:
    """Our own store; falls back to Gemini CLI's cache when it exists."""
    explicit = env("GEMINI_CREDS_FILE")
    if explicit:
        return Path(explicit).expanduser()
    ours = Path.home() / ".resume-tailor" / "gemini_oauth.json"
    cli = Path.home() / ".gemini" / "oauth_creds.json"
    if not ours.exists() and cli.exists():
        return cli
    return ours


@dataclass
class GoogleCreds:
    access_token: str = ""
    refresh_token: str = ""
    expiry_date: int = 0  # ms epoch
    project_id: str = ""

    @property
    def expired(self) -> bool:
        return not self.access_token or (bool(self.expiry_date) and time.time() * 1000 > self.expiry_date - 120_000)


def load_creds() -> GoogleCreds | None:
    path = creds_file()
    if not path.exists():
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not (d.get("refresh_token") or d.get("access_token")):
        return None
    return GoogleCreds(d.get("access_token", ""), d.get("refresh_token", ""),
                       int(d.get("expiry_date") or 0), d.get("project_id", ""))


def save_creds(c: GoogleCreds) -> None:
    path = creds_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "access_token": c.access_token,
        "refresh_token": c.refresh_token,
        "scope": " ".join(SCOPES),
        "token_type": "Bearer",
        "expiry_date": c.expiry_date,
    }
    if c.project_id:
        data["project_id"] = c.project_id
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def refresh(c: GoogleCreds) -> GoogleCreds:
    if not c.refresh_token:
        raise RuntimeError("No Google refresh token. Run `tailor login gemini`.")
    r = httpx.post(TOKEN_URL, data={
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        "grant_type": "refresh_token", "refresh_token": c.refresh_token,
    }, timeout=30)
    if r.status_code >= 400:
        raise RuntimeError(f"Google token refresh failed ({r.status_code}): {r.text[:300]}. Run `tailor login gemini`.")
    d = r.json()
    fresh = GoogleCreds(
        access_token=d["access_token"],
        refresh_token=d.get("refresh_token", c.refresh_token),
        expiry_date=int(time.time() * 1000) + int(d.get("expires_in", 3600)) * 1000,
        project_id=c.project_id,
    )
    save_creds(fresh)
    return fresh


# ---------------- Interactive login (loopback + PKCE) ----------------
class _Handler(BaseHTTPRequestHandler):
    result: dict = {}

    def do_GET(self):  # noqa: N802
        q = parse_qs(urlparse(self.path).query)
        _Handler.result = {k: v[0] for k, v in q.items()}
        ok = "code" in _Handler.result
        body = b"Signed in. You can close this tab and return to the terminal." if ok else b"Sign-in failed."
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def login(log=print) -> GoogleCreds:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    url = f"{AUTH_URL}?" + urlencode({
        "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })
    log("Open this URL in your browser and sign in with your Google account:\n")
    log(url + "\n")
    webbrowser.open(url)

    _Handler.result = {}
    server = HTTPServer(("localhost", REDIRECT_PORT), _Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    deadline = time.time() + LOGIN_TIMEOUT
    while not _Handler.result and time.time() < deadline:
        time.sleep(0.25)
    server.server_close()
    res = _Handler.result
    if "code" not in res:
        raise RuntimeError("Google sign-in was cancelled or timed out.")
    if res.get("state") != state:
        raise RuntimeError("OAuth state mismatch - try again.")

    r = httpx.post(TOKEN_URL, data={
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "code": res["code"],
        "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": REDIRECT_URI,
    }, timeout=60)
    if r.status_code >= 400:
        raise RuntimeError(f"Token exchange failed ({r.status_code}): {r.text[:300]}")
    d = r.json()
    creds = GoogleCreds(
        access_token=d["access_token"], refresh_token=d.get("refresh_token", ""),
        expiry_date=int(time.time() * 1000) + int(d.get("expires_in", 3600)) * 1000,
    )
    save_creds(creds)
    log(f"Saved Google credentials to {creds_file()}")
    return creds


# ---------------- Cloud Code Assist ----------------
class GeminiOAuthLLM(LLM):
    name = "gemini"

    def __init__(self, model: str | None = None):
        super().__init__(model or env("GEMINI_MODEL", "gemini-2.5-pro"))
        self._creds = load_creds()
        self._project = env("GOOGLE_CLOUD_PROJECT") or env("GOOGLE_CLOUD_PROJECT_ID")

    # -- token / project plumbing --
    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token()}",
            "Content-Type": "application/json",
            "User-Agent": env("GEMINI_CLI_USER_AGENT", "GeminiCLI/resume-tailor"),
            "x-goog-api-client": "resume-tailor/0.1.0",
        }

    def _token(self) -> str:
        if self._creds is None:
            raise RuntimeError(f"No Google credentials at {creds_file()}. Run `tailor login gemini`.")
        if self._creds.expired:
            self._creds = refresh(self._creds)
        return self._creds.access_token

    def _post(self, method: str, body: dict) -> dict:
        r = httpx.post(f"{CODE_ASSIST}:{method}", json=body, headers=self._headers(), timeout=600)
        if r.status_code >= 400:
            raise RuntimeError(f"Code Assist {method} failed ({r.status_code}): {r.text[:400]}")
        return r.json()

    def _project_id(self) -> str:
        if self._project:
            return self._project
        meta = {"ideType": "IDE_UNSPECIFIED", "platform": "PLATFORM_UNSPECIFIED", "pluginType": "GEMINI"}
        load = self._post("loadCodeAssist", {"metadata": meta})
        if load.get("cloudaicompanionProject"):
            self._project = load["cloudaicompanionProject"]
        else:
            tier = next((t for t in load.get("allowedTiers") or [] if t.get("isDefault")),
                        {"id": "free-tier", "name": "Free"})
            free = tier.get("id") == "free-tier"
            op = self._post("onboardUser", {
                "tierId": tier.get("id", "free-tier"),
                "cloudaicompanionProject": None if free else None,
                "metadata": meta,
            })
            name = op.get("name")
            for _ in range(60):
                if op.get("done") or not name:
                    break
                time.sleep(3)
                op = self._get_operation(name)
            project = (op.get("response") or {}).get("cloudaicompanionProject") or {}
            self._project = project.get("id", "") if isinstance(project, dict) else str(project)
            if not self._project:
                raise RuntimeError("Could not determine a Code Assist project for this account. "
                                   "Set GOOGLE_CLOUD_PROJECT and retry.")
        if self._creds:
            self._creds.project_id = self._project
            save_creds(self._creds)
        return self._project

    def _get_operation(self, name: str) -> dict:
        r = httpx.get(f"{CODE_ASSIST}/{name}", headers=self._headers(), timeout=60)
        r.raise_for_status()
        return r.json()

    # -- generation --
    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4) -> str:
        gen_cfg: dict = {"temperature": temperature, "maxOutputTokens": max_tokens + 8192}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        body = {
            "model": self.model,
            "project": self._project_id(),
            "request": {
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "systemInstruction": {"role": "user", "parts": [{"text": system}]},
                "generationConfig": gen_cfg,
            },
        }
        data = self._post("generateContent", body)
        payload = data.get("response", data)
        cands = payload.get("candidates") or []
        if not cands:
            raise RuntimeError(f"Gemini returned no candidates: {json.dumps(payload)[:300]}")
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if not text:
            raise RuntimeError(f"Gemini returned an empty response: {json.dumps(payload)[:300]}")
        return text
