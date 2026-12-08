"""Application folders + a SQLite tracker index."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from .config import applications_dir, data_dir
from .utils import slugify

T = TypeVar("T", bound=BaseModel)
STATUSES = ["draft", "applied", "interview", "offer", "rejected", "withdrawn"]


def _db() -> sqlite3.Connection:
    con = sqlite3.connect(data_dir() / "tracker.db")
    con.execute(
        """CREATE TABLE IF NOT EXISTS applications (
            id TEXT PRIMARY KEY, company TEXT, title TEXT, url TEXT, provider TEXT,
            status TEXT DEFAULT 'draft', score REAL, created TEXT, updated TEXT, notes TEXT DEFAULT '')"""
    )
    return con


def new_folder(company: str, title: str) -> Path:
    base = f"{datetime.now():%Y-%m-%d}-{slugify(company, 24)}-{slugify(title, 30)}"
    folder, n = applications_dir() / base, 2
    while folder.exists():
        folder, n = applications_dir() / f"{base}-{n}", n + 1
    folder.mkdir(parents=True)
    return folder


def upsert(app_id: str, **fields) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with _db() as con:
        con.execute("INSERT OR IGNORE INTO applications (id, created, updated) VALUES (?, ?, ?)", (app_id, now, now))
        fields["updated"] = now
        sets = ", ".join(f"{k} = ?" for k in fields)
        con.execute(f"UPDATE applications SET {sets} WHERE id = ?", (*fields.values(), app_id))


def list_apps() -> list[dict]:
    with _db() as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute("SELECT * FROM applications ORDER BY created DESC")]


def resolve(app: str) -> Path:
    """Accept a full path, folder name or unique prefix/substring."""
    p = Path(app)
    if p.is_dir():
        return p
    cands = [d for d in applications_dir().iterdir() if d.is_dir() and app in d.name]
    if len(cands) == 1:
        return cands[0]
    raise FileNotFoundError(f"No unique application matching '{app}' ({len(cands)} matches)")


def save(folder: Path, name: str, obj: BaseModel | str | dict | list) -> Path:
    path = folder / name
    if isinstance(obj, BaseModel):
        path.write_text(obj.model_dump_json(indent=2), encoding="utf-8")
    elif isinstance(obj, (dict, list)):
        path.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    else:
        path.write_text(obj, encoding="utf-8")
    return path


def load(folder: Path, name: str, cls: type[T]) -> T | None:
    path = folder / name
    return cls.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else None
