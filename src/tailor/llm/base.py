from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from ..utils import extract_json

T = TypeVar("T", bound=BaseModel)


class LLM(ABC):
    name: str = "base"

    def __init__(self, model: str):
        self.model = model

    @abstractmethod
    def complete(self, system: str, user: str, *, json_mode: bool = False, max_tokens: int = 8000,
                 temperature: float = 0.4) -> str: ...

    def __repr__(self) -> str:
        return f"{self.name}:{self.model}"


def structured(llm: LLM, system: str, user: str, model_cls: type[T], *, max_tokens: int = 8000,
               temperature: float = 0.3) -> T:
    """Ask for JSON matching a pydantic model; validate and retry once on failure."""
    schema = json.dumps(model_cls.model_json_schema(), separators=(",", ":"))
    sys = (
        f"{system}\n\nRespond ONLY with a single JSON object (no prose, no markdown fences) "
        f"that validates against this JSON Schema:\n{schema}"
    )
    raw = llm.complete(sys, user, json_mode=True, max_tokens=max_tokens, temperature=temperature)
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            return model_cls.model_validate(extract_json(raw))
        except (ValueError, ValidationError) as e:
            last_err = e
            if attempt == 1:
                break
            fix = (
                f"{user}\n\n---\nYour previous reply was invalid:\n{str(e)[:2000]}\n"
                f"Previous reply (truncated):\n{raw[:4000]}\n\nReturn the corrected JSON object only."
            )
            raw = llm.complete(sys, fix, json_mode=True, max_tokens=max_tokens, temperature=0)
    raise RuntimeError(f"{llm} returned invalid {model_cls.__name__}: {last_err}")
