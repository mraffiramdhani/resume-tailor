from __future__ import annotations

from ..config import env
from .agy import AgyLLM, agy_path
from .base import LLM
from .claude_code import ClaudeCLLLM, ClaudeCodeLLM, cli_available, load_creds as claude_creds
from .providers import ClaudeLLM, GeminiLLM, OpenAICompatLLM

# name -> auth modes in fallback order
AUTH_MODES: dict[str, list[str]] = {
    "claude": ["oauth", "cli", "api"],   # CLAUDE_AUTH
    "gemini": ["agy", "api"],            # GEMINI_AUTH
    "deepseek": ["api"],
}


def _claude(model: str | None) -> LLM:
    mode = env("CLAUDE_AUTH", "oauth").lower()
    if mode == "cli":
        return ClaudeCLLLM(model)
    if mode == "api":
        if not env("ANTHROPIC_API_KEY"):
            raise RuntimeError("CLAUDE_AUTH=api but ANTHROPIC_API_KEY is not set.")
        return ClaudeLLM(model)
    if claude_creds() is not None:
        return ClaudeCodeLLM(model)          # your `claude` login
    if env("ANTHROPIC_API_KEY"):
        return ClaudeLLM(model)
    if cli_available():
        return ClaudeCLLLM(model)
    raise RuntimeError(
        "No Claude auth found. Log in by running `claude` (Claude Code), "
        "or set CLAUDE_AUTH=api with ANTHROPIC_API_KEY."
    )


def _gemini_mode() -> str:
    mode = env("GEMINI_AUTH", "agy").lower()
    if mode not in AUTH_MODES["gemini"]:
        raise ValueError(f"GEMINI_AUTH={mode} is not supported; use agy (your Google account through the "
                         "Antigravity CLI) or api (GEMINI_API_KEY).")
    return mode


def _gemini(model: str | None) -> LLM:
    if _gemini_mode() == "api":
        if not (env("GEMINI_API_KEY") or env("GOOGLE_API_KEY")):
            raise RuntimeError("GEMINI_AUTH=api but GEMINI_API_KEY is not set.")
        return GeminiLLM(model)
    if agy_path():
        return AgyLLM(model)                 # your Google account, via `agy acp`
    if env("GEMINI_API_KEY") or env("GOOGLE_API_KEY"):
        return GeminiLLM(model)
    raise RuntimeError("Antigravity CLI (`agy`) not found. Install it and run `tailor login gemini` "
                       "(or set GEMINI_AUTH=api + GEMINI_API_KEY).")


def _deepseek(model: str | None) -> LLM:
    return OpenAICompatLLM(model)


FACTORIES = {"claude": _claude, "gemini": _gemini, "deepseek": _deepseek}


def get_provider(name: str | None = None, model: str | None = None) -> LLM:
    name = (name or env("DEFAULT_PROVIDER", "claude")).lower()
    if name not in FACTORIES:
        raise ValueError(f"Unknown provider '{name}'. Choose from: {', '.join(FACTORIES)}")
    return FACTORIES[name](model or None)


def provider_status() -> dict[str, tuple[str, bool]]:
    """name -> (auth mode in use, is usable)."""
    out: dict[str, tuple[str, bool]] = {}
    mode = env("CLAUDE_AUTH", "oauth").lower()
    if mode == "cli":
        out["claude"] = ("cli", cli_available())
    elif mode == "api":
        out["claude"] = ("api key", bool(env("ANTHROPIC_API_KEY")))
    elif claude_creds() is not None:
        out["claude"] = ("claude code login", True)
    elif env("ANTHROPIC_API_KEY"):
        out["claude"] = ("api key (fallback)", True)
    else:
        out["claude"] = ("cli (fallback)", cli_available())

    if _gemini_mode() == "api":
        out["gemini"] = ("api key", bool(env("GEMINI_API_KEY") or env("GOOGLE_API_KEY")))
    elif agy_path():
        out["gemini"] = ("google account (agy)", True)
    elif env("GEMINI_API_KEY") or env("GOOGLE_API_KEY"):
        out["gemini"] = ("api key (fallback)", True)
    else:
        out["gemini"] = ("agy not installed", False)

    out["deepseek"] = ("api key", bool(env("DEEPSEEK_API_KEY"))
                       or env("DEEPSEEK_BASE_URL", "https://api.deepseek.com") != "https://api.deepseek.com")
    return out


def available_providers() -> dict[str, bool]:
    return {k: ok for k, (_, ok) in provider_status().items()}
