"""Fetching web pages, parsing the job posting and researching the company."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura

from . import prompts
from .config import env
from .llm import LLM, structured
from .models import CompanyResearch, JobPosting, Profile
from .profile import profile_for_prompt
from .utils import numbers_in

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
SUBPAGES = ["", "about", "about-us", "company", "careers", "mission", "values", "blog", "news", "newsroom", "press"]
GENERIC = {"the", "and", "group", "inc", "ltd", "llc", "corp", "company", "technologies", "labs", "systems", "gmbh"}


def company_keys(company: str) -> list[str]:
    """Distinctive words of the company name, used to verify we scraped the right site."""
    words = [w for w in re.split(r"[^A-Za-z0-9]+", company.lower()) if len(w) > 3 and w not in GENERIC]
    return words or [company.lower().strip()]


def mentions_company(text: str, keys: list[str]) -> bool:
    low = text.lower()
    return any(k in low for k in keys)


# Some job boards (e.g. JobStreet) refuse requests without browser-like Accept headers.
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def fetch_page(url: str, max_chars: int = 12000, timeout: float = 15) -> tuple[str, str]:
    """Returns (final URL after redirects, main text); the text is empty if the page could not be read."""
    try:
        r = httpx.get(url, headers=HEADERS, follow_redirects=True, timeout=timeout)
        if r.status_code >= 400 or "html" not in r.headers.get("content-type", "html"):
            return str(r.url), ""
        text = trafilatura.extract(r.text, include_comments=False, include_tables=True) or ""
        return str(r.url), text[:max_chars]
    except Exception:  # noqa: BLE001 - best-effort scrape; any failure means "no text"
        return url, ""


def fetch_text(url: str, max_chars: int = 12000, timeout: float = 15) -> str:
    return fetch_page(url, max_chars, timeout)[1]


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
def web_search(query: str, n: int = 6, news: bool = False, site: str = "") -> list[dict]:
    """Returns [{title, url, snippet}] using Tavily if configured, else DuckDuckGo. `site` limits to one domain."""
    key = env("TAVILY_API_KEY")
    try:
        if key:
            body = {"api_key": key, "query": query, "max_results": n, "topic": "news" if news else "general"}
            if site:
                body["include_domains"] = [site]
            r = httpx.post("https://api.tavily.com/search", headers={"Authorization": f"Bearer {key}"},
                           json=body, timeout=30)
            r.raise_for_status()
            return [
                {"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")}
                for x in r.json().get("results", [])
            ]
        from ddgs import DDGS

        if site:
            query = f"{query} site:{site}"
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
    except Exception:  # noqa: BLE001 - search is best-effort; any backend failure means "no results"
        return []


def find_company_site(company: str) -> str:
    skip = ("linkedin.", "glassdoor.", "indeed.", "wikipedia.", "crunchbase.", "bloomberg.", "facebook.", "x.com", "twitter.")
    for r in web_search(f"{company} official website", n=6):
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
        keys = company_keys(company)
        seen = set()
        for u, t in zip(urls, texts, strict=True):
            if len(t) > 200 and t[:500] not in seen:
                if not mentions_company(t, keys):
                    log(f"      skipped {u} (page never mentions '{company}')")
                    continue
                seen.add(t[:500])
                sources.append({"title": f"Company site: {urlparse(u).path or '/'}", "url": u, "content": t})

    log("Searching recent news...")
    keys = company_keys(company)
    for r in web_search(f"{company}", n=8, news=True):
        if mentions_company(r["title"] + " " + r["snippet"], keys):
            sources.append({"title": r["title"], "url": r["url"], "content": r["snippet"]})
    log("Searching culture / tech / reviews...")
    for q in (f"{company} engineering blog tech stack", f"{company} culture values employees"):
        for r in web_search(q, n=4):
            sources.append({"title": r["title"], "url": r["url"], "content": r["snippet"]})
    return sources, website


def research_company(llm: LLM, jd: JobPosting, profile: Profile, *, website: str = "", log=print
                     ) -> tuple[CompanyResearch, list[dict]]:
    sources, website = gather_sources(jd.company, website or jd.company_url, log=log)
    log(f"Summarising {len(sources)} sources...")
    if not sources:
        log("      no company sources found - the brief will rely on the job posting only")
    material = "\n\n".join(
        f"[{i}] {s['title']} <{s['url']}>\n{s['content'][:5000]}" for i, s in enumerate(sources, 1)
    )[:60000] or "(no sources found - rely on the job posting only)"
    user = (
        f"COMPANY: {jd.company}\nWEBSITE: {website}\n\nJOB POSTING:\n{jd.model_dump_json(indent=1)}\n\n"
        f"CANDIDATE PROFILE:\n{profile_for_prompt(profile)}\n\nSOURCE MATERIAL:\n{material}"
    )
    res = structured(llm, prompts.RESEARCH, user, CompanyResearch)
    res.website = res.website or website
    res = sanitize_research(res, material, numbers_in(profile.all_text()), log=log)
    return res, sources


def sanitize_research(res: CompanyResearch, material: str, extra_numbers: set[str] | None = None,
                      log=print) -> CompanyResearch:
    """Drop research claims whose numbers appear nowhere in the fetched sources.
    This keeps a wrong/irrelevant website from seeding invented company facts.
    Numbers the candidate can legitimately cite (their own achievements) are allowed."""
    src_numbers = numbers_in(material) | (extra_numbers or set())
    dropped: list[str] = []

    def ok(text: str) -> bool:
        return not (numbers_in(text) - src_numbers)

    for field in ("recent_news", "products", "challenges_or_priorities", "talking_points",
                  "tech_stack", "culture_values", "interview_questions"):
        kept = []
        for item in getattr(res, field):
            (kept if ok(item) else dropped).append(item)
        setattr(res, field, kept)
    if res.overview and not ok(res.overview):
        dropped.append(res.overview[:140] + "...")
        res.overview = ""
    res.unverified = dropped
    if dropped:
        log(f"      dropped {len(dropped)} research claim(s) with unsourced numbers")
    return res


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
        sec("Unverified claims (dropped)", r.unverified),
        sec("Sources", [f"[{s.title or s.url}]({s.url})" for s in r.sources]),
    ])


def dump_sources(sources: list[dict]) -> str:
    return json.dumps([{"title": s["title"], "url": s["url"]} for s in sources], indent=2)
