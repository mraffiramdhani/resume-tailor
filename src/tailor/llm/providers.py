from __future__ import annotations

from ..config import env
from .base import LLM


class ClaudeLLM(LLM):
    name = "claude"

    def __init__(self, model: str | None = None):
        super().__init__(model or env("ANTHROPIC_MODEL", "claude-sonnet-4-6"))
        import anthropic

        self.client = anthropic.Anthropic(api_key=env("ANTHROPIC_API_KEY") or None)

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4):
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            temperature=temperature,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")


class GeminiLLM(LLM):
    name = "gemini"

    def __init__(self, model: str | None = None):
        super().__init__(model or env("GEMINI_MODEL", "gemini-2.5-flash"))
        from google import genai

        self.client = genai.Client(api_key=env("GEMINI_API_KEY") or env("GOOGLE_API_KEY") or None)

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4):
        from google.genai import types

        cfg = types.GenerateContentConfig(
            system_instruction=system,
            temperature=temperature,
            # thinking models spend output budget on reasoning; leave headroom
            max_output_tokens=max_tokens + 8000,
            response_mime_type="application/json" if json_mode else None,
        )
        resp = self.client.models.generate_content(model=self.model, contents=user, config=cfg)
        return resp.text or ""


class OpenAICompatLLM(LLM):
    """DeepSeek or any custom OpenAI-compatible endpoint."""

    name = "deepseek"

    def __init__(self, model: str | None = None, *, prefix: str = "DEEPSEEK",
                 default_base: str = "https://api.deepseek.com", default_model: str = "deepseek-chat"):
        super().__init__(model or env(f"{prefix}_MODEL", default_model))
        from openai import OpenAI

        self.client = OpenAI(
            api_key=env(f"{prefix}_API_KEY") or "none",
            base_url=env(f"{prefix}_BASE_URL", default_base),
        )
        self.json_supported = env(f"{prefix}_JSON_MODE", "true").lower() != "false"

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4):
        kwargs = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode and self.json_supported:
            kwargs["response_format"] = {"type": "json_object"}
        resp = self.client.chat.completions.create(**kwargs)
        return resp.choices[0].message.content or ""
