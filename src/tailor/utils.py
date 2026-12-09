from __future__ import annotations

import json
import re
import unicodedata


def slugify(text: str, max_len: int = 40) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:max_len].strip("-") or "x"


def extract_json(raw: str):
    """Parse JSON from an LLM reply, tolerating code fences and chatter."""
    s = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL)
    if fence:
        s = fence.group(1).strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    start, end = s.find("{"), s.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("No JSON object found in model output")
    return json.loads(s[start : end + 1])


NUM_RE = re.compile(r"\d+(?:[.,]\d+)*(?:[kKmM]\b)?")


def numbers_in(text: str) -> set[str]:
    """Numbers as written, thousands separators dropped; '90K' and '90,000' are both '90000', '1.2M' is '1200000'."""
    out = set()
    for raw in NUM_RE.findall(text):
        num = raw.replace(",", "")
        if num[-1] in "kKmM":
            value = float(num[:-1]) * (1_000 if num[-1] in "kK" else 1_000_000)
            num = str(int(value)) if value.is_integer() else str(value)
        out.add(num)
    return out
