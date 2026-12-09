"""Skill-gap report: which skills/tools your saved job matches ask for that your profile doesn't show.

Deterministic (no LLM): capitalised terms are collected from every saved posting, counted once per company,
and compared with the profile. Company names, locations and common words are filtered out.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from . import store
from .jobs import profile_skills, skill_patterns
from .models import Profile
from .softskills import SOFT_SKILLS, evidence as soft_evidence
from .tailoring import STOPWORDS, VENDOR

# A word that looks like a name: 'Docker', 'Next.js', 'C#', 'CI/CD', or 'jQuery' / 'iOS' style.
_WORD = r"(?:CI/CD|UI/UX|[A-Z][A-Za-z0-9+#]*(?:\.[A-Za-z0-9]+)*|[a-z]+[A-Z][A-Za-z0-9+#]*)"
_RUN = re.compile(rf"(?<![\w.+#/-]){_WORD}(?: {_WORD})*(?![\w+#/])")
_STARTERS = ".!?:;\"'-*\u2022\u00b7\u2013\u2014"  # a term right after these (or a line break) starts a sentence
MAX_WORDS = 3  # longer capitalised runs are names or headings
SYNONYMS = {"restful": "rest"}
# A term shortly after these words names a field of study, not a skill: 'Bachelor's in Computer Science'.
_DEGREE_CUE = re.compile(r"(?i)\b(?:degree|bachelor|master|diploma|graduate|major|s1|s2|d3|d4|pendidikan|lulusan|"
                         r"jurusan|sarjana)\b")

# Capitalised words in postings that are not skills (English + Indonesian, which the regional boards use).
COMMON = set(STOPWORDS) | {
    "about", "apply", "bachelor", "bachelors", "benefits", "candidate", "candidates", "career", "company", "contract",
    "degree", "description", "diploma", "employee", "employees", "english", "excellent", "familiar", "familiarity",
    "fresh", "full", "graduate", "graduates", "hybrid", "insurance", "job", "jobs", "join", "knowledge", "level",
    "location", "max", "min", "minimum", "monday", "friday", "saturday", "sunday", "tuesday", "wednesday", "thursday",
    "office", "onsite", "opportunity", "part", "permanent", "position", "proficient", "qualification",
    "qualifications", "remote", "requirement", "salary", "skill", "skills", "time", "understanding", "week",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
    "december", "indonesian", "bahasa", "pt", "tbk", "inc", "ltd", "llc", "co", "corp", "group", "tim", "kerja",
    "minimal", "pengalaman", "lulusan", "memiliki", "mampu", "menguasai", "bersedia", "pria", "wanita", "tahun",
    "diutamakan", "dan", "atau", "dengan", "di", "untuk", "yang", "s1", "d3", "sma", "smk", "id", "us", "uk", "eu",
    "it", "anda", "kami", "kamu", "kita",
    # role words: every matching posting has them
    "developer", "engineer", "programmer", "frontend", "backend", "fullstack", "front", "back", "end",
    "stack", "software", "senior", "junior", "lead", "staff", "intern", "internship", "manager", "specialist",
    "officer", "analyst", "consultant",
}


@dataclass
class GapTerm:
    term: str
    companies: int  # distinct companies whose postings use it
    status: str  # skills: "missing" (never in the profile) | "unlisted" (in the profile text, not a listed skill)
    #              degree fields: "yours" (in the profile) | "other"
    example: str  # a short snippet from one posting, to judge what the term means there


@dataclass
class GapReport:
    postings: int
    companies: int
    gaps: list[GapTerm] = field(default_factory=list)
    degrees: list[GapTerm] = field(default_factory=list)  # fields of study the postings ask for
    strengths: list[tuple[str, int]] = field(default_factory=list)  # (profile skill, companies asking for it)
    soft: list[SoftGap] = field(default_factory=list)  # soft skills the postings ask for


@dataclass
class SoftGap:
    skill: str
    companies: int
    example: str  # how one posting asks for it
    shown_by: str  # what in the profile shows it ("" = nothing yet)


def _snippet(text: str, start: int, end: int, width: int = 60) -> str:
    a, b = max(0, start - width), min(len(text), end + width)
    return ("..." if a else "") + re.sub(r"\s+", " ", text[a:b]).strip() + ("..." if b < len(text) else "")


def term_key(term: str) -> str:
    """Spelling-insensitive key: 'Next.js' / 'NextJS' -> 'next', 'RESTful APIs' / 'REST API' -> 'restapi'."""
    out = []
    for word in re.findall(r"[a-z0-9+#.]+", VENDOR.sub("", term.strip()).lower()):
        w = (re.sub(r"\.?js$", "", word) if len(word) > 2 else word).replace(".", "")
        w = SYNONYMS.get(w, w)
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)  # plural
    return "".join(out)


def _keys_of(text: str, max_words: int = MAX_WORDS) -> set[str]:
    """Keys of every 1-3 word sequence in the text."""
    words = re.findall(r"[a-z0-9+#.]+", text.lower())
    return {term_key(" ".join(words[i:i + n])) for n in range(1, max_words + 1) for i in range(len(words) - n + 1)}


def _skill_keys(profile: Profile) -> set[str]:
    """The listed skills, their comma/slash parts and their single words ('REST APIs' also covers 'API')."""
    keys = set()
    for skill in profile_skills(profile):
        core = re.sub(r"\(.*?\)", "", skill)
        parts = [core, *re.split(r"[,/&]", core)]
        keys |= {term_key(p) for p in parts} | {term_key(w) for p in parts for w in p.split()}
    return keys - {""}


def posting_terms(text: str) -> dict[str, tuple[str, str, bool]]:
    """key -> (spelling, snippet, is a field of study) for the capitalised terms of one posting.

    Sentence- and bullet-initial words are skipped (capitalised anyway), and common words are trimmed from both
    ends: 'Strong React skills' -> 'React', 'S1 Teknik Informatika' -> 'Teknik Informatika'.
    """
    found: dict[str, tuple[str, str, bool]] = {}
    for m in _RUN.finditer(text):
        words = m.group(0).split(" ")
        i = m.start() - 1
        while i >= 0 and text[i] in " \t":
            i -= 1
        if i < 0 or text[i] in _STARTERS or text[i] in "\r\n":
            words = words[1:]
        while words and words[0].lower().rstrip(".") in COMMON:
            words = words[1:]
        while words and words[-1].lower().rstrip(".") in COMMON:
            words = words[:-1]
        if not words or len(words) > MAX_WORDS:
            continue
        term = " ".join(words)
        key = term_key(term)
        if len(key) > 1 and key not in found:
            line_before = text[max(0, m.start() - 80): m.start()].rsplit("\n", 1)[-1]
            snippet = re.sub(r"\s+", " ", text[max(0, m.start() - 45): m.end() + 45]).strip()
            found[key] = (term, f"...{snippet}...", bool(_DEGREE_CUE.search(line_before)))
    return found


def skill_gaps(profile: Profile, postings: list[dict], *, min_share: float = 0.1, top: int = 25) -> GapReport:
    """postings: dicts with url, title, company, location, text (as saved by `tailor find`).

    A term is reported when postings from at least `min_share` of the companies (and at least 2) use it.
    """
    company_of = {p["url"]: term_key(p["company"] or "") or p["url"] for p in postings}
    n_companies = len(set(company_of.values()))
    places = set().union(*(_keys_of(p["location"] or "", 1) for p in postings), _keys_of(profile.location, 1))
    profile_keys = _keys_of(profile.all_text())
    skill_keys = _skill_keys(profile)

    by_term: dict[str, set[str]] = {}
    spelling: dict[str, dict[str, int]] = {}
    as_degree: dict[str, int] = {}  # occurrences that read as a field of study
    example: dict[str, str] = {}
    for p in postings:
        own_name = _keys_of(p["company"] or "", 1)  # postings often start with the company's name
        for key, (term, snippet, degree) in posting_terms(p["text"] or "").items():
            words = {term_key(w) for w in term.split(" ")}
            if words <= own_name or words <= places:
                continue
            by_term.setdefault(key, set()).add(company_of[p["url"]])
            spelling.setdefault(key, {}).setdefault(term, 0)
            spelling[key][term] += 1
            as_degree[key] = as_degree.get(key, 0) + degree
            example.setdefault(key, snippet)

    need = max(2, math.ceil(min_share * n_companies))
    gaps, degrees = [], []
    for key, companies in by_term.items():
        if len(companies) < need:
            continue
        counts = spelling[key]
        term = max(counts.items(), key=lambda kv: kv[1])[0]
        if as_degree[key] * 2 > sum(counts.values()):
            degrees.append(GapTerm(term=term, companies=len(companies), example=example[key],
                                   status="yours" if key in profile_keys else "other"))
        elif key not in skill_keys:
            gaps.append(GapTerm(term=term, companies=len(companies), example=example[key],
                                status="unlisted" if key in profile_keys else "missing"))
    gaps.sort(key=lambda g: (-g.companies, g.term.lower()))
    degrees.sort(key=lambda g: (-g.companies, g.term.lower()))

    strengths = []
    for skill, pattern in skill_patterns(profile_skills(profile)).items():
        hits = {company_of[p["url"]] for p in postings if pattern.search(f"{p['title']}\n{p['text']}".lower())}
        strengths.append((skill, len(hits)))
    strengths.sort(key=lambda s: (-s[1], s[0].lower()))

    soft = []
    for skill in SOFT_SKILLS:
        asking, sample = set(), ""
        for p in postings:
            m = skill.asks.search(p["text"] or "")
            if m:
                asking.add(company_of[p["url"]])
                sample = sample or _snippet(p["text"], m.start(), m.end())
        if len(asking) >= need:
            shown = soft_evidence(profile, skill)
            soft.append(SoftGap(skill=skill.name, companies=len(asking), example=sample,
                                shown_by=shown[0][1] if shown else ""))
    soft.sort(key=lambda s: (-s.companies, s.skill))
    return GapReport(postings=len(postings), companies=n_companies, gaps=gaps[:top], degrees=degrees[:top],
                     strengths=strengths, soft=soft)


def saved_postings() -> list[dict]:
    """Every saved posting except the ones you ignored."""
    return [p for p in store.known_jobs().values() if p["status"] != "ignored"]
