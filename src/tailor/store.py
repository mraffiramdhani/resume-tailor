"""Application folders + a SQLite tracker index."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from .config import applications_dir, data_dir
from .models import JobLead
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
    con.execute(
        """CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE NOT NULL, title TEXT, company TEXT,
            location TEXT, source TEXT, text TEXT, score REAL, matched TEXT, fit REAL, fit_reason TEXT,
            status TEXT DEFAULT 'new', app_id TEXT, found TEXT, updated TEXT)"""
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
    """Tracked applications, newest first; rows whose folder was deleted by hand are skipped."""
    root = applications_dir()
    with _db() as con:
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT * FROM applications ORDER BY created DESC").fetchall()
    return [dict(r) for r in rows if (root / r["id"]).is_dir()]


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


# ---------------- Job postings found by `tailor find` ----------------
JOB_COLUMNS = "id, url, title, company, location, source, score, matched, fit, fit_reason, status, app_id, found"


def save_jobs(leads: list[JobLead]) -> None:
    """Insert or refresh postings by URL; keeps their id, status and an earlier LLM fit if none is given."""
    now = datetime.now().isoformat(timespec="seconds")
    with _db() as con:
        con.executemany(
            """INSERT INTO jobs (url, title, company, location, source, text, score, matched, fit, fit_reason,
                                 found, updated)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(url) DO UPDATE SET
                 title = excluded.title, company = excluded.company, location = excluded.location,
                 source = excluded.source, text = excluded.text, score = excluded.score,
                 matched = excluded.matched, updated = excluded.updated,
                 fit = COALESCE(excluded.fit, jobs.fit),
                 fit_reason = CASE WHEN excluded.fit IS NULL THEN jobs.fit_reason ELSE excluded.fit_reason END""",
            [(j.url, j.title, j.company, j.location, j.source, j.text, j.score, json.dumps(j.matched), j.fit,
              j.fit_reason, now, now) for j in leads],
        )


def _job_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["matched"] = json.loads(d["matched"] or "[]")
    return d


def list_jobs(include_all: bool = False) -> list[dict]:
    """Saved postings, best first. Only 'new' ones unless include_all."""
    where = "" if include_all else "WHERE status = 'new'"
    with _db() as con:
        con.row_factory = sqlite3.Row
        rows = con.execute(f"SELECT {JOB_COLUMNS} FROM jobs {where} ORDER BY COALESCE(fit, score) DESC, score DESC")
        return [_job_row(r) for r in rows]


def get_job(job_id: int) -> dict:
    with _db() as con:
        con.row_factory = sqlite3.Row
        row = con.execute(f"SELECT {JOB_COLUMNS}, text FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise KeyError(f"No saved job posting with id {job_id} (see `tailor jobs`)")
    return _job_row(row)


def known_jobs() -> dict[str, dict]:
    """url -> saved posting (with its text) for every posting ever saved."""
    with _db() as con:
        con.row_factory = sqlite3.Row
        return {r["url"]: dict(r) for r in con.execute(
            "SELECT url, title, company, location, source, text, status FROM jobs")}


def update_job(job_id: int, **fields) -> None:
    fields["updated"] = datetime.now().isoformat(timespec="seconds")
    sets = ", ".join(f"{k} = ?" for k in fields)
    with _db() as con:
        cur = con.execute(f"UPDATE jobs SET {sets} WHERE id = ?", (*fields.values(), job_id))
    if cur.rowcount == 0:
        raise KeyError(f"No saved job posting with id {job_id} (see `tailor jobs`)")
