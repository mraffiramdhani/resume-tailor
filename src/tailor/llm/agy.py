"""Gemini via your Google account, through the Antigravity CLI (`agy`).

Runs `agy acp` - the Agent Client Protocol server editors use (JSON-RPC over stdio) - so sign-in, quota and model
access all come from your own `agy` login; this app never handles Google credentials. Each completion is a fresh
ACP session in an empty scratch directory: the task instructions are appended to the agent's system prompt, the
agent is told to answer as a plain text generator, and any tool permission it asks for is denied.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import weakref

from ..config import env
from .base import LLM

PROTOCOL_VERSION = 1
AUTH_REQUIRED = -32000
METHOD_NOT_FOUND = -32601
LOGS = "~/.gemini/antigravity-cli/log"

INSTRUCTIONS = """You are running as a text-generation backend for the Resume Tailor app, not as a coding agent.
- Do not use any tools: do not read or write files, run commands, browse or search. Everything you need is in the
  request.
- Reply with exactly the output the request asks for. When it asks for JSON, reply with a single JSON object and
  nothing else (no prose, no code fences).
- Write in English unless the request explicitly asks for another language; this overrides any other language
  preference you have been given.

TASK INSTRUCTIONS:
"""


def agy_path() -> str | None:
    return shutil.which("agy")


def agy_command() -> list[str]:
    exe = agy_path()
    if not exe:
        raise RuntimeError("Antigravity CLI (`agy`) not found on PATH. Install it from "
                           "https://antigravity.google/docs/install?tab=cli, then run `tailor login gemini`.")
    return [exe, "acp", "--sandbox"]


class AgyError(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def _stop(proc: subprocess.Popen, workdir: tempfile.TemporaryDirectory) -> None:
    with contextlib.suppress(OSError):
        if proc.stdin:
            proc.stdin.close()
    with contextlib.suppress(OSError):
        proc.terminate()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)
    workdir.cleanup()


class AgyLLM(LLM):
    """One `agy acp` process per instance, started on first use; one ACP session per completion."""

    name = "gemini"

    def __init__(self, model: str | None = None):
        # "" = whatever model agy defaults to; otherwise an agy model id such as "gemini-4-neon"
        super().__init__(model or env("AGY_MODEL"))
        self.thinking = env("AGY_THINKING")  # low | medium | high | xhigh; "" = agy's default
        self._cmd = agy_command()
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._ids = itertools.count(1)
        self._workdir: tempfile.TemporaryDirectory | None = None

    def __repr__(self) -> str:
        return f"gemini:agy/{self.model or 'default'}"

    # ---------------- JSON-RPC plumbing ----------------
    def _start(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        self._workdir = tempfile.TemporaryDirectory(prefix="resume-tailor-agy-")
        self._lines = queue.Queue()
        self._proc = subprocess.Popen(self._cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, cwd=self._workdir.name, text=True, encoding="utf-8")
        weakref.finalize(self, _stop, self._proc, self._workdir)
        threading.Thread(target=self._pump, args=(self._proc, self._lines), daemon=True).start()
        self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": "resume-tailor", "version": "0.1.0"},
        }, timeout=60)

    @staticmethod
    def _pump(proc: subprocess.Popen, lines: queue.Queue) -> None:
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    def _send(self, message: dict) -> None:
        self._proc.stdin.write(json.dumps(message) + "\n")
        self._proc.stdin.flush()

    def _answer(self, request: dict) -> None:
        """Requests the agent sends us: deny every tool permission, support nothing else."""
        if request["method"] == "session/request_permission":
            options = request["params"].get("options", [])
            reject = next((o for o in options if o.get("kind", "").startswith("reject")), None)
            outcome = {"outcome": "selected", "optionId": reject["optionId"]} if reject else {"outcome": "cancelled"}
            self._send({"jsonrpc": "2.0", "id": request["id"], "result": {"outcome": outcome}})
        else:
            self._send({"jsonrpc": "2.0", "id": request["id"],
                        "error": {"code": METHOD_NOT_FOUND, "message": f"{request['method']} is not supported"}})

    def _request(self, method: str, params: dict, *, timeout: float, on_update=None) -> dict:
        request_id = next(self._ids)
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AgyError(f"agy did not answer {method} within {timeout:.0f}s")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                continue
            if line is None:
                raise AgyError(f"agy acp exited unexpectedly (its logs are in {LOGS})")
            if not line.lstrip().startswith("{"):
                continue
            message = json.loads(line)
            if "method" in message:
                if "id" in message:
                    self._answer(message)
                elif message["method"] == "session/update" and on_update:
                    on_update(message["params"]["update"])
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                err = message["error"]
                raise AgyError(f"agy {method} failed: {err.get('message', err)}", err.get("code"))
            return message.get("result") or {}

    # ---------------- Completion ----------------
    def _configure(self, session_id: str, session: dict) -> None:
        options = {o["id"]: o for o in session.get("configOptions", [])}
        for config_id, value in (("model", self.model), ("thought_level", self.thinking)):
            if not value:
                continue
            allowed = [o["value"] for o in options.get(config_id, {}).get("options", [])]
            if value not in allowed:
                raise RuntimeError(f"agy has no {config_id} '{value}'. Choose one of: {', '.join(allowed)}")
            self._request("session/set_config_option",
                          {"sessionId": session_id, "configId": config_id, "value": value}, timeout=60)

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4) -> str:
        # agy picks its own sampling settings and output budget; json_mode is carried by the instructions
        self._start()
        try:
            session = self._request("session/new", {
                "cwd": self._workdir.name, "mcpServers": [],
                "_meta": {"antigravity": {"systemPrompt": {"append": INSTRUCTIONS + system}}},
            }, timeout=120)
        except AgyError as e:
            if e.code == AUTH_REQUIRED:
                raise RuntimeError("Antigravity CLI is not signed in. Run `tailor login gemini` "
                                   "(or `agy` once) and try again.") from e
            raise
        session_id = session["sessionId"]
        answer: list[str] = []

        def on_update(update: dict) -> None:
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk" and update.get("content", {}).get("type") == "text":
                answer.append(update["content"]["text"])
            elif kind == "tool_call":
                answer.clear()  # keep only what the agent says after its last tool attempt

        try:
            self._configure(session_id, session)
            result = self._request("session/prompt", {"sessionId": session_id,
                                                      "prompt": [{"type": "text", "text": user}]},
                                   timeout=900, on_update=on_update)
            if result.get("stopReason") in ("refusal", "cancelled"):
                raise RuntimeError(f"agy stopped without an answer ({result['stopReason']})")
            return "".join(answer)
        finally:
            with contextlib.suppress(AgyError):
                self._request("session/close", {"sessionId": session_id}, timeout=30)
