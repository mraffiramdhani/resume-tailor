"""Find job postings related to the master profile: crawl job boards, score them against it, save them."""
from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx

from . import prompts, store
from .companies import REMOTE_COMPANIES
from .config import env
from .llm import LLM, structured
from .models import JobFitList, JobLead, Profile
from .profile import profile_for_prompt
from .research import HEADERS, fetch_page, web_search
from .tailoring import VENDOR
from .utils import slugify

Log = Callable[[str], None]

MIN_TEXT = 300  # same bar parse_job applies to a downloaded posting
TITLE_WEIGHT = 0.4  # the rest of the score is skill coverage
WORLDWIDE = ("worldwide", "anywhere", "global")
SENIORITY = {"senior", "sr", "junior", "jr", "lead", "principal", "staff", "mid", "intern", "internship", "head",
             "associate", "i", "ii", "iii"}
ROLE_SYNONYMS = {"engineer": "developer", "programmer": "developer", "dev": "developer"}

# Regional boards only cover some countries.
JOBSTREET_HOSTS = {"indonesia": "id.jobstreet.com", "malaysia": "my.jobstreet.com",
                   "singapore": "sg.jobstreet.com", "philippines": "ph.jobstreet.com"}
GLINTS_COUNTRIES = {"indonesia": "ID", "singapore": "SG", "vietnam": "VN", "malaysia": "MY", "taiwan": "TW"}
KALIBRR_COUNTRIES = {"indonesia", "philippines"}

# ATS domains searched via the web search backend; the pattern is a single posting (not a board index).
ATS_SITES = {
    "greenhouse.io": re.compile(r"https://[a-z0-9.-]*greenhouse\.io/[^/?#]+/jobs/\d+"),
    "jobs.lever.co": re.compile(r"https://jobs\.lever\.co/[^/?#]+/[0-9a-f-]{36}"),
    "jobs.smartrecruiters.com": re.compile(r"https://jobs\.smartrecruiters\.com/[^/?#]+/\d+[^/?#]*"),
}

LINKEDIN_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_POSTING = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{}"
_LI_CARD = re.compile(r'data-entity-urn="urn:li:jobPosting:(\d+)"(.*?)(?=data-entity-urn="urn:li:jobPosting:|\Z)',
                      re.DOTALL)

# We Work Remotely: the latest postings plus the developer categories (each feed holds only its newest items).
WWR_CATEGORIES = ("front-end", "back-end", "full-stack")
WWR_FEEDS = ["https://weworkremotely.com/remote-jobs.rss",
             *(f"https://weworkremotely.com/categories/remote-{c}-programming-jobs.rss" for c in WWR_CATEGORIES)]
HN_SEARCH = "https://hn.algolia.com/api/v1/search_by_date"
HN_ITEM = "https://hn.algolia.com/api/v1/items/{}"
HIMALAYAS_SEARCH = "https://himalayas.app/jobs/api/search"
HIMALAYAS_PAGE = 20  # search results per page
GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/{}/jobs"
LEVER = "https://api.lever.co/v0/postings/{}"
ASHBY = "https://api.ashbyhq.com/posting-api/job-board/{}"
NOT_REMOTE = re.compile(r"\b(hybrid|onsite|on-site|in[- ]person|in[- ]office)\b", re.IGNORECASE)
REMOTE_HINT = re.compile(r"\b(remote|home[- ]based|anywhere|work from home)\b", re.IGNORECASE)
REMOTE_WORDS = re.compile(r"\b(remote|fully|only|ok|friendly|first|preferred|possible|home|based)\b|[^\w\s.]",
                          re.IGNORECASE)
_RSS_ITEM = re.compile(r"<item\b[^>]*>(.*?)</item>", re.DOTALL)
_RSS_FIELD = re.compile(r"<([\w:]+)[^>]*>(.*?)</\1>", re.DOTALL)


# ---------------- What to search for ----------------
@dataclass
class SearchPlan:
    titles: list[str]
    location: str = ""
    remote: bool = True
    skills: list[str] = field(default_factory=list)
    regions: list[str] = field(default_factory=list)  # extra accepted locations for remote roles (JOB_REGIONS)


def target_titles(profile: Profile, n: int = 3) -> list[str]:
    """Headline + most recent role titles, without qualifiers: 'IT Developer - CRM Project' -> 'IT Developer'."""
    out: list[str] = []
    seen: set[str] = set()
    for cand in (profile.headline.split("|")[0], *(r.title for r in profile.experience)):
        t = re.split(r"\s+[-\u2013\u2014@]\s+|,", re.sub(r"\(.*?\)", "", cand))[0].strip()
        key = re.sub(r"[^a-z0-9]", "", t.lower())
        if key and key not in seen and len(t.split()) <= 6:
            seen.add(key)
            out.append(t)
    return out[:n]


def country(location: str) -> str:
    """'Jakarta Selatan, Indonesia' -> 'Indonesia'."""
    return location.split(",")[-1].strip()


def profile_skills(profile: Profile) -> list[str]:
    return list(dict.fromkeys([*profile.skills, *(s for r in profile.roles() for b in r.bullets for s in b.skills)]))


def plan_from_profile(profile: Profile, *, titles: list[str] | None = None, location: str | None = None,
                      remote: bool = True) -> SearchPlan:
    titles = [t.strip() for t in titles or [] if t.strip()] or target_titles(profile)
    if not titles:
        raise ValueError("No job titles to search for: add a headline or roles to your profile, or pass titles.")
    return SearchPlan(
        titles=titles,
        location=country(profile.location) if location is None else location.strip(),
        remote=remote,
        skills=profile_skills(profile),
        regions=[r.strip() for r in env("JOB_REGIONS").split(",") if r.strip()],
    )


# ---------------- Scoring ----------------
def _title_tokens(text: str) -> set[str]:
    t = re.sub(r"\b(front|back|full)[\s-]+(end|stack)\b", r"\1\2", text.lower())
    return {ROLE_SYNONYMS.get(w, w) for w in re.findall(r"[a-z0-9+#]+", t)} - SENIORITY


def title_match(title: str, targets: list[str]) -> float:
    """Best share of a target title's words that the posting title contains (0-1)."""
    got = _title_tokens(title)
    shares = [len(want & got) / len(want) for want in map(_title_tokens, targets) if want]
    return max(shares, default=0.0)


def skill_patterns(skills: list[str]) -> dict[str, re.Pattern]:
    """One regex per distinct profile skill: 'React.js' also matches 'React' and 'ReactJS'; 'AWS (S3)' matches 'AWS';
    'REST APIs' matches 'RESTful API'.

    Spellings of the same skill ('JavaScript (ES6+)' and 'JavaScript') count once.
    """
    pats: dict[str, re.Pattern] = {}
    for skill in skills:
        alts: set[str] = set()
        for part in re.split(r"[,/&]", re.sub(r"\(.*?\)", "", skill)):
            p = VENDOR.sub("", part.strip()).lower()
            if len(p) < 2:
                continue
            if len(p) > 3 and p.endswith("s") and not p.endswith(("ss", "js")):
                p = p[:-1]  # plural; the pattern allows an optional 's'
            variants = {p, re.sub(r"\brest\b", "restful", p)}
            if p.endswith(".js"):
                variants |= {p[:-3], p[:-3] + "js"}
            alts |= {re.escape(v) for v in variants}
        if alts:
            pat = re.compile(r"(?<![a-z0-9])(?:" + "|".join(sorted(alts)) + r")s?(?![a-z])")
            if all(pat.pattern != seen.pattern for seen in pats.values()):
                pats[skill] = pat
    return pats


def score_lead(lead: JobLead, titles: list[str], patterns: dict[str, re.Pattern]) -> None:
    """0-100: title similarity plus how many profile skills the posting mentions.

    Full skill credit needs about half the profile's skills (4-10), so long skill lists don't saturate the score.
    """
    text = f"{lead.title}\n{lead.text}".lower()
    lead.matched = [skill for skill, pat in patterns.items() if pat.search(text)]
    skill_share = min(1.0, len(lead.matched) / min(10, max(4, len(patterns) // 2)))
    lead.score = round(100 * (TITLE_WEIGHT * title_match(lead.title, titles) + (1 - TITLE_WEIGHT) * skill_share))


# ---------------- Sources ----------------
def _get(url: str, headers: dict[str, str] | None = None, **params) -> httpx.Response:
    r = httpx.get(url, params=params or None, headers={**HEADERS, **(headers or {})}, follow_redirects=True,
                  timeout=30)
    r.raise_for_status()
    return r


def _clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def html_to_text(fragment: str) -> str:
    """Readable text from a posting's HTML description, keeping paragraphs and list items on their own lines."""
    if "&lt;" in fragment:  # some APIs send escaped HTML
        fragment = html.unescape(fragment)
    s = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|ul|ol|h[1-6]|tr)>", "\n", fragment)
    s = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?i)<li[^>]*>", "- ", s)))
    lines = (re.sub(r"[ \t\xa0]+", " ", line).strip() for line in s.splitlines())
    return "\n".join(line for line in lines if line)


def remote_allowed(where: str, plan: SearchPlan) -> bool:
    """A remote role's stated location must allow the candidate's country (or a JOB_REGIONS entry)."""
    low = where.lower()
    terms = [*WORLDWIDE, *(r.lower() for r in plan.regions), *([plan.location.lower()] if plan.location else [])]
    return not low.strip() or any(t in low for t in terms)


def _card_field(card: str, cls: str) -> str:
    m = re.search(rf'class="[^"]*\b{cls}\b[^"]*"[^>]*>(.*?)</(?:h3|h4|span|a)>', card, re.DOTALL)
    return _clean(m.group(1)) if m else ""


def linkedin(plan: SearchPlan) -> list[JobLead]:
    """LinkedIn's public (logged-out) job search."""
    leads = []
    for title in plan.titles:
        for remote in ([False, True] if plan.remote else [False]):
            params = {"keywords": title, "location": plan.location or "Worldwide", "start": 0}
            if remote:
                params["f_WT"] = 2
            for job_id, card in _LI_CARD.findall(_get(LINKEDIN_SEARCH, **params).text):
                where = _card_field(card, "job-search-card__location")
                leads.append(JobLead(
                    url=f"https://www.linkedin.com/jobs/view/{job_id}", source="linkedin",
                    title=_card_field(card, "base-search-card__title"),
                    company=_card_field(card, "base-search-card__subtitle"),
                    location=f"{where} (remote)" if remote else where,
                ))
    return leads


def jobstreet(plan: SearchPlan) -> list[JobLead]:
    host = JOBSTREET_HOSTS.get(plan.location.lower())
    if not host:
        return []
    leads = []
    for title in plan.titles:
        for path in [f"/{slugify(title, 60)}-jobs", *([f"/{slugify(title, 60)}-jobs/remote"] if plan.remote else [])]:
            m = re.search(r"window\.SEEK_REDUX_DATA\s*=\s*(\{.*?\});\s*\n", _get(f"https://{host}{path}").text,
                          re.DOTALL)
            if not m:
                continue
            data = json.loads(m.group(1).replace(":undefined", ":null"))  # the page embeds a JS literal
            for j in data["results"]["results"]["jobs"]:
                leads.append(JobLead(
                    url=f"https://{host}/job/{j['id']}", title=j["title"], source="jobstreet",
                    company=j.get("companyName") or (j.get("advertiser") or {}).get("description", ""),
                    location=", ".join(loc["label"] for loc in j.get("locations") or []),
                ))
    return leads


def glints(plan: SearchPlan) -> list[JobLead]:
    code = GLINTS_COUNTRIES.get(plan.location.lower())
    if not code:
        return []
    base = "https://glints.com/id/en/opportunities/jobs"
    leads = []
    for title in plan.titles:
        page = _get(f"{base}/explore", keyword=title, country=code).text
        m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', page, re.DOTALL)
        if not m:
            continue
        for j in json.loads(m.group(1))["props"]["pageProps"]["initialJobs"]["jobsInPage"]:
            where = ", ".join(x for x in ((j.get("location") or {}).get("name"),
                                          (j.get("country") or {}).get("name")) if x)
            if j.get("workArrangementOption") == "REMOTE":
                where += " (remote)"
            leads.append(JobLead(url=f"{base}/{slugify(j['title'], 60)}/{j['id']}", title=j["title"],
                                 company=(j.get("company") or {}).get("name", ""), location=where, source="glints"))
    return leads


def kalibrr(plan: SearchPlan) -> list[JobLead]:
    if plan.location.lower() not in KALIBRR_COUNTRIES:
        return []
    leads = []
    for title in plan.titles:
        for j in _get("https://www.kalibrr.com/kjs/job_board/search", limit=30, offset=0, text=title).json()["jobs"]:
            addr = (j.get("google_location") or {}).get("address_components") or {}
            remote = bool(j.get("is_work_from_home"))
            if addr.get("country") and addr["country"].lower() != plan.location.lower() and not remote:
                continue
            code = (j.get("company") or {}).get("code", "")
            where = ", ".join(x for x in (addr.get("city"), addr.get("country")) if x)
            leads.append(JobLead(
                url=f"https://www.kalibrr.com/c/{code}/jobs/{j['id']}/{j.get('slug', '')}".rstrip("/"),
                title=j["name"], company=j.get("company_name", ""), source="kalibrr",
                location=f"{where} (remote)" if remote else where,
                text=html_to_text(f"{j.get('description') or ''}\n{j.get('qualifications') or ''}"),
            ))
    return leads


def _split_ats_title(raw: str, slug: str) -> tuple[str, str]:
    """Search-result title -> (job title, company). Greenhouse: 'Job Application for X at Y'; Lever: 'Y - X'."""
    raw = re.sub(r"^Job Application for\s+", "", raw).strip()
    if " at " in raw:
        t, c = raw.rsplit(" at ", 1)
        return t.strip(), c.strip()
    key = re.sub(r"[^a-z0-9]", "", slug.lower())[:5]
    for sep in (" - ", " | ", " \u2013 "):
        if sep in raw:
            a, b = (x.strip() for x in raw.split(sep, 1))
            if re.sub(r"[^a-z0-9]", "", a.lower())[:5] == key:
                return b, a
            if re.sub(r"[^a-z0-9]", "", b.lower())[:5] == key:
                return a, b
    return raw, slug.replace("-", " ").title()


def ats(plan: SearchPlan) -> list[JobLead]:
    """Company career pages (Greenhouse, Lever, SmartRecruiters) found through the web search backend."""
    where = " OR ".join(f'"{w}"' for w in [*([plan.location] if plan.location else []),
                                            *(["remote"] if plan.remote else [])])
    leads = []
    for title in plan.titles:
        for site, pattern in ATS_SITES.items():
            for r in web_search(f'"{title}" {where}'.strip(), n=10, site=site):
                m = pattern.match(r["url"])
                if m:
                    job_title, company = _split_ats_title(r["title"], m.group(0).split("/")[3])
                    leads.append(JobLead(url=m.group(0), title=job_title, company=company, source="ats"))
    return leads


def remotive(plan: SearchPlan) -> list[JobLead]:
    """Remotive's public API (remote roles only). One call per crawl: their API asks for few requests."""
    if not plan.remote:
        return []
    return [
        JobLead(url=j["url"], title=j["title"], company=j.get("company_name", ""), source="remotive",
                location=f"Remote ({j['candidate_required_location']})" if j.get("candidate_required_location")
                else "Remote",
                text=html_to_text(j.get("description", "")))
        for j in _get("https://remotive.com/api/remote-jobs").json()["jobs"]
        if remote_allowed(j.get("candidate_required_location", ""), plan)
    ]


def remoteok(plan: SearchPlan) -> list[JobLead]:
    """Remote OK's public API (remote roles only; their terms ask to link back to the posting, which we keep)."""
    if not plan.remote:
        return []
    return [
        JobLead(url=j["url"], title=j.get("position", ""), company=j.get("company", ""), source="remoteok",
                location=f"Remote ({j['location']})" if j.get("location") else "Remote",
                text=html_to_text(j.get("description", "")))
        for j in _get("https://remoteok.com/api").json()[1:]  # first item is the legal notice
        if j.get("url") and remote_allowed(j.get("location", ""), plan)
    ]


def rss_items(xml: str) -> list[dict[str, str]]:
    """An RSS feed's items as {tag: text}. Regex-based because some boards publish feeds that are not
    well-formed XML; CDATA is unwrapped as is, other text is entity-decoded."""
    items = []
    for body in _RSS_ITEM.findall(xml):
        fields: dict[str, str] = {}
        for tag, raw in _RSS_FIELD.findall(body):
            value = raw.strip()
            cdata = value.startswith("<![CDATA[") and value.endswith("]]>")
            fields.setdefault(tag, value[9:-3].strip() if cdata else html.unescape(value))
        items.append(fields)
    return items


def weworkremotely(plan: SearchPlan) -> list[JobLead]:
    """We Work Remotely's public RSS feeds (remote roles only)."""
    if not plan.remote:
        return []
    leads = []
    for feed in WWR_FEEDS:
        for item in rss_items(_get(feed).text):
            company, _, title = _clean(item.get("title", "")).partition(": ")
            region = _clean(item.get("region", ""))
            if title and item.get("link") and remote_allowed(region, plan):
                leads.append(JobLead(url=item["link"].split("?", 1)[0], title=title, company=company,
                                     location=f"Remote ({region})" if region else "Remote", source="weworkremotely",
                                     text=html_to_text(item.get("description", ""))))
    return leads


def realworkfromanywhere(plan: SearchPlan) -> list[JobLead]:
    """Real Work From Anywhere's RSS feed: every posting is open worldwide."""
    if not plan.remote:
        return []
    leads = []
    for item in rss_items(_get("https://www.realworkfromanywhere.com/rss.xml").text):
        company = _clean(item.get("author", ""))
        title = _clean(item.get("title", ""))
        if company and title.lower().endswith(f" at {company.lower()}"):
            title = title[: -len(company) - 4]
        title = re.sub(r"\s*\((?:fully )?remote\)", "", title, flags=re.IGNORECASE).strip()
        if title and item.get("link"):
            leads.append(JobLead(url=item["link"], title=title, company=company, location="Remote (anywhere)",
                                 source="realworkfromanywhere", text=html_to_text(item.get("description", ""))))
    return leads


def workingnomads(plan: SearchPlan) -> list[JobLead]:
    """Working Nomads' public job feed (remote roles only)."""
    if not plan.remote:
        return []
    return [
        JobLead(url=j["url"], title=j.get("title", ""), company=j.get("company_name", ""), source="workingnomads",
                location=f"Remote ({j['location']})" if j.get("location") else "Remote",
                text=html_to_text(j.get("description", "")))
        for j in _get("https://www.workingnomads.com/api/exposed_jobs/").json()
        if j.get("url") and remote_allowed(j.get("location", ""), plan)
    ]


def remote_scope_ok(where: str, plan: SearchPlan) -> bool:
    """A remote role's location field ('REMOTE (worldwide)', 'Remote - US', 'Home based - EMEA'): hybrid/onsite never
    counts; a bare 'Remote' does; otherwise what remains must allow the candidate ('US' does not, 'worldwide' does)."""
    if NOT_REMOTE.search(where):
        return False
    scope = re.sub(r"\s+", " ", REMOTE_WORDS.sub(" ", where)).strip()
    return remote_allowed(scope, plan)


def hn_lead(post: dict, plan: SearchPlan) -> JobLead | None:
    """One top-level Who-is-hiring comment, usually 'Company | Role | Location | REMOTE | ...' on its first line.
    Kept when it is remote and open to the candidate, or names the candidate's country."""
    text = html_to_text(post.get("text", "").replace("<p>", "\n"))
    header = text.split("\n", 1)[0].strip("* ")
    parts = [p.strip() for p in header.split("|") if p.strip()]
    if len(parts) < 2:
        return None
    remote = next((p for p in parts if "remote" in p.lower() and remote_scope_ok(p, plan)), None) if plan.remote else None
    local = next((p for p in parts if plan.location and plan.location.lower() in p.lower()), None)
    if not (remote or local):
        return None
    return JobLead(url=f"https://news.ycombinator.com/item?id={post['id']}",
                   title=max(parts[1:], key=lambda p: title_match(p, plan.titles)),
                   company=re.sub(r"\s*\(.*?\)\s*$", "", parts[0]), location=remote or local,
                   source="hackernews", text=text)


def hackernews(plan: SearchPlan) -> list[JobLead]:
    """The latest 'Ask HN: Who is hiring?' thread, through Hacker News' official Algolia API."""
    hits = _get(HN_SEARCH, tags="story,author_whoishiring", hitsPerPage=5).json()["hits"]
    story = next((h for h in hits if h.get("title", "").startswith("Ask HN: Who is hiring")), None)
    if story is None:
        return []
    posts = _get(HN_ITEM.format(story["objectID"])).json().get("children", [])
    return [lead for post in posts if post.get("text") and (lead := hn_lead(post, plan))]


def himalayas(plan: SearchPlan, pages: int = 2) -> list[JobLead]:
    """Himalayas' remote-jobs search API: each target title, limited to postings open to the candidate's country
    (or worldwide). Free; HIMALAYAS_API_KEY raises the shared rate limit. Postings keep their himalayas.app link,
    as Himalayas asks."""
    if not plan.remote:
        return []
    key = env("HIMALAYAS_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else None
    where = {"country": plan.location} if plan.location else {"worldwide": "true"}
    leads = []
    for title in plan.titles:
        for page in range(1, pages + 1):
            found = _get(HIMALAYAS_SEARCH, headers=headers, q=title, page=page, ai_training="hide", **where).json()
            for j in found["jobs"]:
                limits = j.get("locationRestrictions") or []
                if not j.get("guid") or not remote_allowed(", ".join(limits), plan):
                    continue
                if not limits:
                    label = "Remote (anywhere)"
                elif len(limits) > 3:
                    label = f"Remote ({len(limits)} countries incl. {plan.location or limits[0]})"
                else:
                    label = f"Remote ({', '.join(limits)})"
                leads.append(JobLead(url=j["guid"], title=j.get("title", ""), company=j.get("companyName", ""),
                                     location=label, source="himalayas", text=html_to_text(j.get("description", ""))))
            if len(found["jobs"]) < HIMALAYAS_PAGE:
                break
    return leads


def company_boards() -> list[tuple[str, str, str]]:
    """(name, ats, board): the built-in remote-first employers plus JOB_COMPANIES entries like 'greenhouse:gitlab'."""
    extra = []
    for entry in filter(None, (e.strip() for e in env("JOB_COMPANIES").split(","))):
        ats_name, _, board = entry.partition(":")
        if ats_name not in BOARD_READERS or not board:
            raise ValueError(f"JOB_COMPANIES entry '{entry}' must look like greenhouse:<board>, lever:<company> "
                             "or ashby:<board>")
        extra.append((board, ats_name, board))
    return [*REMOTE_COMPANIES, *extra]


def company_post_where(title: str, where: str, remote: bool, plan: SearchPlan) -> str | None:
    """Location label for a company-board posting worth keeping: a relevant title, and either remote and open
    to the candidate or located in their country. None = skip."""
    if title_match(title, plan.titles) == 0:
        return None
    if remote and plan.remote and remote_scope_ok(where, plan):
        if REMOTE_HINT.search(where):
            return where
        return f"Remote ({where})" if where else "Remote"
    if plan.location and plan.location.lower() in where.lower():
        return where
    return None


def _greenhouse(name: str, board: str, plan: SearchPlan) -> list[JobLead]:
    leads = []
    for j in _get(GREENHOUSE.format(board)).json()["jobs"]:
        where = (j.get("location") or {}).get("name", "")
        label = company_post_where(j.get("title", ""), where, bool(REMOTE_HINT.search(where)), plan)
        if label:  # the list has no descriptions; fetch them only for postings worth keeping
            content = _get(f"{GREENHOUSE.format(board)}/{j['id']}").json().get("content", "")
            leads.append(JobLead(url=j["absolute_url"], title=j["title"], company=name, location=label,
                                 source="companies", text=html_to_text(content)))
    return leads


def _lever(name: str, board: str, plan: SearchPlan) -> list[JobLead]:
    leads = []
    for j in _get(LEVER.format(board), mode="json").json():
        cats = j.get("categories") or {}
        where = ", ".join(cats.get("allLocations") or [cats.get("location") or ""])
        remote = j.get("workplaceType") == "remote" or bool(REMOTE_HINT.search(where))
        label = company_post_where(j.get("text", ""), where, remote, plan)
        if label:
            sections = [f"{s.get('text', '')}\n{html_to_text(s.get('content', ''))}" for s in j.get("lists") or []]
            text = "\n\n".join([j.get("descriptionPlain", ""), *sections, j.get("additionalPlain", "")])
            leads.append(JobLead(url=j["hostedUrl"], title=j["text"], company=name, location=label,
                                 source="companies", text=text.strip()))
    return leads


def _ashby(name: str, board: str, plan: SearchPlan) -> list[JobLead]:
    leads = []
    for j in _get(ASHBY.format(board)).json()["jobs"]:
        if j.get("isListed") is False:
            continue
        places = [j.get("location") or "", *(s.get("location", "") for s in j.get("secondaryLocations") or [])]
        where = ", ".join(p for p in places if p)
        kind = (j.get("workplaceType") or "").lower()
        remote = kind == "remote" or (bool(j.get("isRemote")) and kind not in ("hybrid", "onsite"))
        label = company_post_where(j.get("title", ""), where, remote, plan)
        if label:
            text = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", ""))
            leads.append(JobLead(url=j["jobUrl"], title=j["title"], company=name, location=label,
                                 source="companies", text=text))
    return leads


BOARD_READERS: dict[str, Callable[[str, str, SearchPlan], list[JobLead]]] = {
    "greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby}


def companies(plan: SearchPlan) -> list[JobLead]:
    """Job boards of remote-first employers (Greenhouse, Lever and Ashby public APIs): relevant titles that are
    remote and open to the candidate, or in their country. A board that fails is skipped."""
    boards = company_boards()

    def read(entry: tuple[str, str, str]) -> list[JobLead] | Exception:
        name, ats_name, board = entry
        try:
            return BOARD_READERS[ats_name](name, board, plan)
        except Exception as e:  # noqa: BLE001 - one moved or closed board must not hide the others
            return e

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(read, boards))
    if results and all(isinstance(r, Exception) for r in results):
        raise RuntimeError(f"no company board could be read ({results[0]})")
    return [lead for r in results if not isinstance(r, Exception) for lead in r]


SOURCES: dict[str, Callable[[SearchPlan], list[JobLead]]] = {
    "linkedin": linkedin, "jobstreet": jobstreet, "glints": glints, "kalibrr": kalibrr,
    "ats": ats, "remotive": remotive, "remoteok": remoteok, "weworkremotely": weworkremotely,
    "realworkfromanywhere": realworkfromanywhere, "workingnomads": workingnomads, "hackernews": hackernews,
    "himalayas": himalayas, "companies": companies,
}


def default_sources() -> list[str]:
    return [s.strip() for s in env("JOB_SOURCES").split(",") if s.strip()] or list(SOURCES)


# ---------------- Crawl ----------------
def _run_source(name: str, plan: SearchPlan) -> tuple[list[JobLead], str]:
    try:
        found = SOURCES[name](plan)
    except Exception as e:  # noqa: BLE001 - one broken or blocked board must not stop the crawl
        return [], f"      ! {name} failed: {e}"
    return found, f"      {name}: {len(found)} postings"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _dedupe(leads: Iterable[JobLead]) -> list[JobLead]:
    """Same URL, or the same title at the same company listed on several boards."""
    urls: set[str] = set()
    keys: set[tuple[str, str]] = set()
    out = []
    for lead in leads:
        key = (_norm(lead.title), _norm(lead.company))
        if lead.url in urls or (lead.company and key in keys):
            continue
        urls.add(lead.url)
        keys.add(key)
        out.append(lead)
    return out


def _fetch_url(lead: JobLead) -> str:
    if lead.source == "linkedin":
        return LINKEDIN_POSTING.format(lead.url.rsplit("/", 1)[-1])
    return lead.url


def _still_open(lead: JobLead, final_url: str) -> bool:
    """Closed ATS postings redirect to the company's board index."""
    return lead.source != "ats" or any(p.match(final_url) for p in ATS_SITES.values())


def _download(leads: list[JobLead], log: Log) -> None:
    todo = [x for x in leads if not x.text]
    if not todo:
        return
    log(f"Reading {len(todo)} postings...")
    with ThreadPoolExecutor(max_workers=6) as ex:
        pages = list(ex.map(lambda x: fetch_page(_fetch_url(x), max_chars=20000), todo))
    for lead, (final_url, page_text) in zip(todo, pages, strict=True):
        # JobStreet pages end with site boilerplate (safety notice, salary teaser)
        text = page_text.split("Report this job ad")[0] if lead.source == "jobstreet" else page_text
        lead.text = text if _still_open(lead, final_url) else ""


def fit_check(llm: LLM, profile: Profile, leads: list[JobLead], batch: int = 8) -> None:
    """Ask the LLM how well the profile fits each posting; sets fit and fit_reason."""
    for start in range(0, len(leads), batch):
        chunk = leads[start:start + batch]
        postings = "\n\n".join(f"### POSTING {n}: {x.title} @ {x.company or '?'} ({x.location or '?'})\n{x.text[:3000]}"
                               for n, x in enumerate(chunk, 1))
        user = f"CANDIDATE PROFILE:\n{profile_for_prompt(profile)}\n\nPOSTINGS:\n{postings}"
        for item in structured(llm, prompts.JOB_FIT, user, JobFitList, temperature=0).items:
            if 1 <= item.index <= len(chunk):
                lead = chunk[item.index - 1]
                lead.fit = max(0, min(100, item.fit))
                blockers = f" Blockers: {'; '.join(item.dealbreakers)}" if item.dealbreakers else ""
                lead.fit_reason = item.reason + blockers


def find_jobs(profile: Profile, *, titles: list[str] | None = None, location: str | None = None,
              remote: bool = True, sources: list[str] | None = None, limit: int = 60, min_score: int = 30,
              llm: LLM | None = None, check: int = 10, log: Log = print) -> list[JobLead]:
    """Crawl the sources, keep postings that match the profile, save them, return them best first.

    `limit` caps how many postings are downloaded; `check` > 0 with an `llm` adds an LLM fit check of the top ones.
    Postings you ignored or already tailored are skipped.
    """
    plan = plan_from_profile(profile, titles=titles, location=location, remote=remote)
    names = sources or default_sources()
    unknown = sorted(set(names) - set(SOURCES))
    if unknown:
        raise ValueError(f"Unknown job source(s): {', '.join(unknown)}. Use: {', '.join(SOURCES)}")
    log(f"Searching {', '.join(names)} for {' / '.join(plan.titles)} in {plan.location or 'any location'}"
        f"{' + remote' if plan.remote else ''}...")
    with ThreadPoolExecutor(max_workers=len(names)) as ex:
        results = list(ex.map(lambda n: _run_source(n, plan), names))
    for _, message in results:
        log(message)

    known = store.known_jobs()
    leads = []
    for lead in _dedupe(x for found, _ in results for x in found):
        seen = known.get(lead.url)
        if seen and seen["status"] != "new":
            continue
        if seen and not lead.text:
            lead.text = seen["text"]
        if title_match(lead.title, plan.titles) > 0:
            leads.append(lead)
    # download the most relevant-looking postings first; ones that came with their text are free
    leads.sort(key=lambda x: (title_match(x.title, plan.titles), bool(x.text)), reverse=True)
    missing = [x for x in leads if not x.text]
    if len(missing) > limit:
        log(f"      reading the {limit} best-titled of {len(missing)} postings (raise the limit for more)")
    leads = [x for x in leads if x.text] + missing[: max(0, limit)]
    _download(leads, log)

    patterns = skill_patterns(plan.skills)
    hits = []
    for lead in leads:
        if len(lead.text) >= MIN_TEXT:
            score_lead(lead, plan.titles, patterns)
            if lead.score >= min_score:
                hits.append(lead)
    hits.sort(key=lambda x: x.score, reverse=True)
    log(f"{len(hits)} postings match your profile (score >= {min_score}).")

    if llm and check > 0 and hits:
        log(f"Checking fit of the top {min(check, len(hits))} with {llm}...")
        try:
            fit_check(llm, profile, hits[:check])
        except Exception as e:  # noqa: BLE001 - the fit check is optional; keep the crawl results
            log(f"      ! LLM fit check failed: {e}")
    # saved postings this crawl didn't match are re-scored too, so the saved list stays comparable
    crawled = {x.url for x in hits}
    stale = [JobLead(url=k["url"], title=k["title"] or "", company=k["company"] or "", location=k["location"] or "",
                     source=k["source"] or "", text=k["text"] or "")
             for k in known.values() if k["status"] == "new" and k["url"] not in crawled]
    for lead in stale:
        score_lead(lead, plan.titles, patterns)
    store.save_jobs(hits + stale)
    return sorted(hits, key=lambda x: (x.fit if x.fit is not None else x.score, x.score), reverse=True)
