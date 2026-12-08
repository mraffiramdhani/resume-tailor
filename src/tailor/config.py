from __future__ import annotations

import os
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv(usecwd=True))


def home() -> Path:
    return Path(os.getenv("TAILOR_HOME") or Path.cwd()).resolve()


def profile_path() -> Path:
    return home() / "profile.yaml"


def applications_dir() -> Path:
    p = home() / "applications"
    p.mkdir(parents=True, exist_ok=True)
    return p


def data_dir() -> Path:
    p = home() / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def page_size() -> str:
    return "A4" if env("PAGE_SIZE", "Letter").upper() == "A4" else "Letter"
