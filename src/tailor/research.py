"""Fetching web pages, parsing the job posting and researching the company."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura

from . import prompts
from .config import env
from .llm import LLM, structured
from .models import CompanyResearch, JobPosting, Profile
from .profile import profile_for_prompt

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
SUBPAGES = ["", "about", "about-us", "company", "careers", "mission", "values", "blog", "news", "newsroom", "press"]


def fetch_text(url: str, max_chars: int = 12000, timeout: float = 15) -> str:
    try:
        r = httpx.get(url, headers={"User-Agent": UA}, follow_redirects=True, timeout=timeout)
        if r.status_code >= 400 or "html" not in r.headers.get("content-type", "html"):
            return ""
        text = trafilatura.extract(r.text, include_comments=False, include_tables=True) or ""
        return text[:max_chars]
    except Exception:
        return ""


# ---------------- Job posting ----------------
def parse_job(llm: LLM, *, url: str = "", text: str = "") -> tuple[JobPosting, str]:
    raw = text.strip()
    if not raw and url:
        raw = fetch_text(url, max_chars=20000)
        if len(raw) < 300:
            raise RuntimeError(
                "Could not read the job posting from that URL (it may need JavaScript or a login). "
                "Paste the job description text instead."
            )
    if not raw:
        raise ValueError("Provide a job URL or job description text.")
    jd = structured(llm, prompts.JD_PARSE, f"JOB POSTING (source: {url or 'pasted'}):\n{raw}", JobPosting)
    return jd, raw


# ---------------- Search helpers ----------------
def _search(query: str, n: int = 6, news: bool = False) -> list[dict]:
    """Returns [{title, url, snippet}] using Tavily if configured, else DuckDuckGo."""
    key = env("TAVILY_API_KEY")
    try:
        if key:
            r = httpx.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {key}"},
                json={"api_key": key, "query": query, "max_results": n, "topic": "news" if news else "general"},
                timeout=30,
            )
            r.raise_for_status()
            return [
                {"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")}
                for x in r.json().get("results", [])
            ]
        from ddgs import DDGS

        with DDGS() as d:
            rows = d.news(query, max_results=n) if news else d.text(query, max_results=n)
        return [
            {
                "title": x.get("title", ""),
                "url": x.get("url") or x.get("href", ""),
                "snippet": (x.get("date", "") + " " + x.get("body", "")).strip(),
            }
            for x in rows or []
        ]
    except Exception:
        return []


def find_company_site(company: str) -> str:
    skip = ("linkedin.", "glassdoor.", "indeed.", "wikipedia.", "crunchbase.", "bloomberg.", "facebook.", "x.com", "twitter.")
    for r in _search(f"{company} official website", n=6):
        u = r["url"]
        if u and not any(s in u for s in skip):
            p = urlparse(u)
            return f"{p.scheme}://{p.netloc}"
    return ""


# ---------------- Company research ----------------
def gather_sources(company: str, website: str, log=print) -> tuple[list[dict], str]:
    sources: list[dict] = []
    if not website:
        log(f"Searching for {company}'s website...")
        website = find_company_site(company)
    if website:
        base = website if website.endswith("/") else website + "/"
        urls = [urljoin(base, p) for p in SUBPAGES]
        log(f"Reading {len(urls)} pages on {base}...")
        with ThreadPoolExecutor(max_workers=6) as ex:
            texts = list(ex.map(lambda u: fetch_text(u, 6000), urls))
        seen = set()
        for u, t in zip(urls, texts):
            if len(t) > 200 and t[:500] not in seen:
                seen.add(t[:500])
                sources.append({"title": f"Company site: {urlparse(u).path or '/'}", "url": u, "content": t})

    log("Searching recent news...")
    for r in _search(f"{company}", n=8, news=True):
        sources.append({"title": r["title"], "url": r["url"], "content": r["snippet"]})
    log("Searching culture / tech / reviews...")
    for q in (f"{company} engineering blog tech stack", f"{company} culture values employees"):
        for r in _search(q, n=4):
            sources.append({"title": r["title"], "url": r["url"], "content": r["snippet"]})
    return sources, website


def research_company(llm: LLM, jd: JobPosting, profile: Profile, *, website: str = "", log=print
                     ) -> tuple[CompanyResearch, list[dict]]:
    sources, website = gather_sources(jd.company, website or jd.company_url, log=log)
    log(f"Summarising {len(sources)} sources...")
    material = "\n\n".join(
        f"[{i}] {s['title']} <{s['url']}>\n{s['content'][:5000]}" for i, s in enumerate(sources, 1)
    )[:60000] or "(no sources found - rely on the job posting only)"
    user = (
        f"COMPANY: {jd.company}\nWEBSITE: {website}\n\nJOB POSTING:\n{jd.model_dump_json(indent=1)}\n\n"
        f"CANDIDATE PROFILE:\n{profile_for_prompt(profile)}\n\nSOURCE MATERIAL:\n{material}"
    )
    res = structured(llm, prompts.RESEARCH, user, CompanyResearch)
    res.website = res.website or website
    return res, sources


def research_brief_md(r: CompanyResearch, jd: JobPosting) -> str:
    def sec(title, items):
        return f"## {title}\n" + ("\n".join(f"- {i}" for i in items) if items else "_n/a_") + "\n"

    return "\n".join([
        f"# {r.company} - research brief\n",
        f"**Role:** {jd.title}  \n**Website:** {r.website or 'n/a'}\n",
        f"## Overview\n{r.overview or '_n/a_'}\n",
        sec("Products / services", r.products),
        sec("Recent news", r.recent_news),
        sec("Culture & values", r.culture_values),
        sec("Tech stack", r.tech_stack),
        sec("Priorities / challenges", r.challenges_or_priorities),
        sec("Your talking points", r.talking_points),
        sec("Questions to ask them", r.interview_questions),
        sec("Sources", [f"[{s.title or s.url}]({s.url})" for s in r.sources]),
    ])


def dump_sources(sources: list[dict]) -> str:
    return json.dumps([{"title": s["title"], "url": s["url"]} for s in sources], indent=2)
