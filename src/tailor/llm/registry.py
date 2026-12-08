from __future__ import annotations

from typing import Callable

from ..config import env
from .base import LLM
from .providers import ClaudeLLM, GeminiLLM, OpenAICompatLLM

# name -> (factory, env var that must be set)
PROVIDERS: dict[str, tuple[Callable[[str | None], LLM], str]] = {
    "claude": (lambda m: ClaudeLLM(m), "ANTHROPIC_API_KEY"),
    "gemini": (lambda m: GeminiLLM(m), "GEMINI_API_KEY"),
    "deepseek": (lambda m: OpenAICompatLLM(m), "DEEPSEEK_API_KEY"),
}


def available_providers() -> dict[str, bool]:
    out = {}
    for name, (_, key) in PROVIDERS.items():
        ok = bool(env(key))
        if name == "gemini":
            ok = ok or bool(env("GOOGLE_API_KEY"))
        if name == "deepseek":  # local/custom endpoints may not need a key
            ok = ok or env("DEEPSEEK_BASE_URL", "https://api.deepseek.com") != "https://api.deepseek.com"
        out[name] = ok
    return out


def get_provider(name: str | None = None, model: str | None = None) -> LLM:
    name = (name or env("DEFAULT_PROVIDER", "claude")).lower()
    if name not in PROVIDERS:
        raise ValueError(f"Unknown provider '{name}'. Choose from: {', '.join(PROVIDERS)}")
    return PROVIDERS[name][0](model or None)
