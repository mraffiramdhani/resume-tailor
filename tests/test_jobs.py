"""Offline tests for job discovery: search planning, scoring and the crawl/save flow with fake boards."""
import json

import pytest

from tailor import jobs, store
from tailor.llm import LLM
from tailor.models import JobLead, Profile
from tailor.profile import assign_ids

PROFILE = assign_ids(Profile.model_validate({
    "name": "Ana Putri", "location": "Jakarta Selatan, Indonesia",
    "headline": "Front-End Developer (React.js) | TypeScript",
    "skills": ["React.js", "TypeScript", "JavaScript (ES6+)", "CSS", "Git", "SQL"],
    "experience": [
        {"organization": "Acme", "title": "IT Developer \u2013 CRM Project",
         "bullets": [{"text": "Built the CRM front end", "skills": ["Node.js"]}]},
        {"organization": "Beta", "title": "Frontend Developer"},
    ],
}))
STRONG = "We build with React, TypeScript, JavaScript and CSS, reviewed in Git, backed by SQL. " * 5
WEAK = "Some CSS knowledge helps. " * 20
SOURCES = ["board", "broken"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TAILOR_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def boards(monkeypatch):
    """One fake board with duplicates, an off-topic role, pages to download, and a board that fails."""
    def board(plan):
        return [
            JobLead(url="https://b/1", title="Frontend Developer", company="Acme", source="board", text=STRONG),
            JobLead(url="https://b/1-copy", title="Frontend Developer", company="Acme", source="board", text=STRONG),
            JobLead(url="https://b/2", title="Sales Manager", company="Acme", source="board", text=STRONG),
            JobLead(url="https://b/3", title="Senior Front End Engineer", company="Beta", source="board"),
            JobLead(url="https://b/4", title="Frontend Developer", company="Gamma", source="board"),
            JobLead(url="https://job-boards.greenhouse.io/delta/jobs/7", title="Frontend Developer", company="Delta",
                    source="ats"),
        ]

    def broken(plan):
        raise RuntimeError("blocked")

    pages = {
        "https://b/3": ("https://b/3", WEAK),
        "https://b/4": ("https://b/4", "Apply now"),  # unreadable posting
        # closed Greenhouse postings redirect to the board index
        "https://job-boards.greenhouse.io/delta/jobs/7": ("https://job-boards.greenhouse.io/delta?error=true", STRONG),
    }
    monkeypatch.setattr(jobs, "SOURCES", {"board": board, "broken": broken})
    monkeypatch.setattr(jobs, "fetch_page", lambda url, max_chars=0: pages[url])


class FitLLM(LLM):
    name = "fake"

    def __init__(self):
        super().__init__("fit-1")

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4):
        assert "POSTING 2" in user
        return json.dumps({"items": [
            {"index": 1, "fit": 20, "reason": "Asks for 8 years.", "dealbreakers": ["8+ years"]},
            {"index": 2, "fit": 90, "reason": "Strong React match."},
        ]})


def test_plan_from_profile():
    plan = jobs.plan_from_profile(PROFILE)
    # role qualifiers dropped; "Frontend Developer" duplicates the headline's "Front-End Developer"
    assert plan.titles == ["Front-End Developer", "IT Developer"]
    assert plan.location == "Indonesia"
    assert "Node.js" in plan.skills  # bullet skills count too
    custom = jobs.plan_from_profile(PROFILE, titles=[" UI Engineer ", " "], location="")
    assert custom.titles == ["UI Engineer"] and custom.location == ""


def test_scoring_prefers_relevant_postings():
    patterns = jobs.skill_patterns(jobs.profile_skills(PROFILE))
    good = JobLead(url="g", title="Senior Front End Engineer", text="ReactJS, TypeScript, JavaScript, CSS, Git.")
    bad = JobLead(url="b", title="Backend Developer", text="Java services on GitHub, NoSQL stores.")
    for lead in (good, bad):
        jobs.score_lead(lead, ["Front-End Developer"], patterns)
    assert good.score > bad.score
    assert {"React.js", "TypeScript", "JavaScript (ES6+)", "CSS", "Git"} <= set(good.matched)
    assert bad.matched == []  # GitHub is not Git, NoSQL is not SQL
    assert list(jobs.skill_patterns(["JavaScript (ES6+)", "JavaScript", "React.js"])) == ["JavaScript (ES6+)", "React.js"]


def test_remote_roles_must_allow_the_candidates_country():
    plan = jobs.plan_from_profile(PROFILE)
    assert jobs.remote_allowed("Worldwide", plan)
    assert jobs.remote_allowed("", plan)
    assert jobs.remote_allowed("Indonesia, Malaysia", plan)
    assert not jobs.remote_allowed("USA only", plan)
    plan.regions = ["APAC"]
    assert jobs.remote_allowed("APAC timezones", plan)


def test_find_jobs_filters_dedupes_and_saves(home, boards):
    logs = []
    found = jobs.find_jobs(PROFILE, sources=SOURCES, log=logs.append)

    assert [x.url for x in found] == ["https://b/1", "https://b/3"]
    assert any("broken failed: blocked" in m for m in logs)
    saved = store.list_jobs()
    assert [r["url"] for r in saved] == ["https://b/1", "https://b/3"]
    assert "React.js" in saved[0]["matched"]
    assert store.get_job(saved[0]["id"])["text"] == STRONG


def test_ignored_postings_stay_hidden_and_ids_stay_stable(home, boards):
    jobs.find_jobs(PROFILE, sources=SOURCES, log=lambda m: None)
    first, second = store.list_jobs()
    store.update_job(first["id"], status="ignored")

    again = jobs.find_jobs(PROFILE, sources=SOURCES, log=lambda m: None)

    assert [x.url for x in again] == [second["url"]]
    assert [r["id"] for r in store.list_jobs()] == [second["id"]]
    assert {r["url"]: r["status"] for r in store.list_jobs(include_all=True)}[first["url"]] == "ignored"
    with pytest.raises(KeyError):
        store.update_job(999, status="ignored")


def test_llm_fit_check_reorders_and_survives_a_plain_recrawl(home, boards):
    found = jobs.find_jobs(PROFILE, sources=SOURCES, llm=FitLLM(), check=5, log=lambda m: None)

    assert [(x.url, x.fit) for x in found] == [("https://b/3", 90), ("https://b/1", 20)]
    assert store.list_jobs()[0]["url"] == "https://b/3"
    assert "Blockers: 8+ years" in store.list_jobs()[1]["fit_reason"]

    jobs.find_jobs(PROFILE, sources=SOURCES, log=lambda m: None)  # no LLM this time
    assert [r["fit"] for r in store.list_jobs()] == [90, 20]


class FakeResponse:
    def __init__(self, body):
        self.body = body
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self.text)


@pytest.fixture
def feeds(monkeypatch):
    """Serves canned board responses by URL; returns the dict to fill."""
    served: dict[str, object] = {}
    monkeypatch.setattr(jobs, "_get", lambda url, **params: FakeResponse(served[url]))
    return served


def test_rss_items_tolerate_cdata_entities_and_broken_xml():
    xml = ('<rss><channel><item><title><![CDATA[Dev at A & B]]></title><link>https://x/1?utm=rss</link>'
           '<media:content url="https://img?a=1&b=2" /><description>&lt;p&gt;Hi &amp; bye&lt;/p&gt;</description>'
           '</item><item><title>Second</title></item></channel></rss>')
    first, second = jobs.rss_items(xml)
    assert first == {"title": "Dev at A & B", "link": "https://x/1?utm=rss", "description": "<p>Hi & bye</p>"}
    assert second == {"title": "Second"}


def test_weworkremotely_splits_company_and_keeps_regions_open_to_the_candidate(feeds):
    item = ("<item><title>{t}</title><region>{r}</region><link>https://weworkremotely.com/remote-jobs/{s}"
            "?utm_source=rss</link><description><![CDATA[<p>{d}</p>]]></description></item>")
    rss = "<rss><channel>" + "".join(item.format(t=t, r=r, s=s, d=STRONG) for t, r, s in [
        ("Acme: Senior Frontend Developer", "Anywhere in the World", "acme-fe"),
        ("Beta: Frontend Developer", "USA Only", "beta-fe")]) + "</channel></rss>"
    for url in jobs.WWR_FEEDS:
        feeds[url] = rss
    leads = jobs.weworkremotely(jobs.plan_from_profile(PROFILE))
    assert {(x.company, x.title, x.url, x.location) for x in leads} == {
        ("Acme", "Senior Frontend Developer", "https://weworkremotely.com/remote-jobs/acme-fe",
         "Remote (Anywhere in the World)")}
    assert leads[0].text.startswith("We build with React")
    assert jobs.weworkremotely(jobs.plan_from_profile(PROFILE, remote=False)) == []


def test_realworkfromanywhere_cleans_titles(feeds):
    feeds["https://www.realworkfromanywhere.com/rss.xml"] = (
        "<rss><item><title><![CDATA[Frontend Developer (Remote) at Nimbus Labs]]></title>"
        "<link>https://www.realworkfromanywhere.com/jobs/fe-nimbus-1</link>"
        "<author><![CDATA[Nimbus Labs]]></author><description><![CDATA[<p>Build UIs</p>]]></description></item></rss>")
    (lead,) = jobs.realworkfromanywhere(jobs.plan_from_profile(PROFILE))
    assert (lead.title, lead.company, lead.location) == ("Frontend Developer", "Nimbus Labs", "Remote (anywhere)")


def test_workingnomads_filters_by_location(feeds):
    feeds["https://www.workingnomads.com/api/exposed_jobs/"] = [
        {"url": "https://wn/1", "title": "Frontend Developer", "company_name": "A", "location": "Global",
         "description": "<p>React</p>"},
        {"url": "https://wn/2", "title": "Frontend Developer", "company_name": "B", "location": "USA"},
    ]
    assert [x.url for x in jobs.workingnomads(jobs.plan_from_profile(PROFILE))] == ["https://wn/1"]


@pytest.mark.parametrize(("header", "kept"), [
    ("We The Flywheel | Senior Frontend Engineer | REMOTE (worldwide) | Contract", True),
    ("Grist Labs | Frontend Developer | Full-time | REMOTE", True),
    ("Nimbus | Frontend Developer | Jakarta, Indonesia | ONSITE", True),
    ("Tasig | Frontend Developer | REMOTE (US; East Coast time preferred) | 2027", False),
    ("Coveo | Frontend Developer | Canada, US | Hybrid/Remote", False),
    ("Furnace | Frontend Developer | Cape Coral, FL (mostly in person, some remote)", False),
    ("Technical Sales Manager", False),
])
def test_hacker_news_headers(header, kept):
    lead = jobs.hn_lead({"id": 7, "text": f"{header}<p>{STRONG}"}, jobs.plan_from_profile(PROFILE))
    assert (lead is not None) is kept
    if lead:
        assert lead.title.endswith("Frontend Engineer") or lead.title == "Frontend Developer"
        assert lead.url == "https://news.ycombinator.com/item?id=7" and lead.text.endswith(STRONG.strip())


def test_hacker_news_reads_the_latest_who_is_hiring_thread(feeds):
    feeds[jobs.HN_SEARCH] = {"hits": [{"title": "Ask HN: Who wants to be hired? (December 2026)", "objectID": "1"},
                                      {"title": "Ask HN: Who is hiring? (December 2026)", "objectID": "2"}]}
    feeds[jobs.HN_ITEM.format("2")] = {"children": [
        {"id": 3, "text": f"Acme (YC W24) | Frontend Developer | REMOTE<p>{STRONG}"}, {"id": 4, "text": None}]}
    (lead,) = jobs.hackernews(jobs.plan_from_profile(PROFILE))
    assert (lead.company, lead.location, lead.source) == ("Acme", "REMOTE", "hackernews")


@pytest.mark.parametrize(("where", "ok"), [
    ("Home based - Worldwide", True), ("Remote", True), ("Remote - Indonesia", True), ("Anywhere", True),
    ("Home based - EMEA", False), ("Remote, US", False), ("Hybrid - Remote", False), ("US- REMOTE", False)])
def test_remote_scope_of_a_location_field(where, ok):
    assert jobs.remote_scope_ok(where, jobs.plan_from_profile(PROFILE)) is ok


def test_himalayas_searches_each_title_for_the_candidates_country(feeds, monkeypatch):
    seen = []

    def fake_get(url, headers=None, **params):
        seen.append(params)
        return FakeResponse({"jobs": [
            {"guid": "https://himalayas.app/companies/a/jobs/fe", "title": "Frontend Developer", "companyName": "A",
             "locationRestrictions": ["Indonesia"], "description": "<p>React</p>"},
            {"guid": "https://himalayas.app/companies/b/jobs/fe", "title": "Frontend Developer", "companyName": "B",
             "locationRestrictions": [], "description": "<p>React</p>"},
            {"guid": "https://himalayas.app/companies/c/jobs/fe", "title": "Frontend Developer", "companyName": "C",
             "locationRestrictions": ["United States"]},
        ]})

    monkeypatch.setattr(jobs, "_get", fake_get)
    plan = jobs.plan_from_profile(PROFILE)
    leads = jobs.himalayas(plan)
    assert [p["q"] for p in seen] == plan.titles  # a short page ends the title's search
    assert all(p["country"] == "Indonesia" and p["ai_training"] == "hide" for p in seen)
    assert {(x.company, x.location) for x in leads} == {("A", "Remote (Indonesia)"), ("B", "Remote (anywhere)")}


def test_company_boards_read_greenhouse_lever_and_ashby(feeds, monkeypatch):
    monkeypatch.setattr(jobs, "REMOTE_COMPANIES", [("Gh", "greenhouse", "gh"), ("Lv", "lever", "lv"),
                                                   ("Ab", "ashby", "ab"), ("Gone", "greenhouse", "gone")])
    feeds[jobs.GREENHOUSE.format("gh")] = {"jobs": [
        {"id": 1, "title": "Frontend Developer", "location": {"name": "Home based - Worldwide"},
         "absolute_url": "https://gh/1"},
        {"id": 2, "title": "Frontend Developer", "location": {"name": "Remote - US"}, "absolute_url": "https://gh/2"},
        {"id": 3, "title": "Sales Manager", "location": {"name": "Remote"}, "absolute_url": "https://gh/3"}]}
    feeds[jobs.GREENHOUSE.format("gh") + "/1"] = {"content": "&lt;p&gt;React and TypeScript&lt;/p&gt;"}
    feeds[jobs.LEVER.format("lv")] = [
        {"text": "Frontend Developer", "workplaceType": "onsite", "hostedUrl": "https://lv/1",
         "categories": {"location": "Jakarta, Indonesia"}, "descriptionPlain": "Build UIs",
         "lists": [{"text": "Requirements", "content": "<li>React</li>"}]},
        {"text": "Frontend Developer", "workplaceType": "onsite", "hostedUrl": "https://lv/2",
         "categories": {"location": "Berlin"}}]
    feeds[jobs.ASHBY.format("ab")] = {"jobs": [
        {"title": "Frontend Developer", "location": "Indonesia", "isRemote": True, "workplaceType": "Remote",
         "jobUrl": "https://ab/1", "descriptionPlain": "React"},
        {"title": "Frontend Developer", "location": "Singapore", "isRemote": True, "workplaceType": "Hybrid",
         "jobUrl": "https://ab/2"},
        {"title": "Frontend Developer", "location": "Remote", "isListed": False, "jobUrl": "https://ab/3"}]}
    leads = {x.url: x for x in jobs.companies(jobs.plan_from_profile(PROFILE))}  # "gone" has no feed: skipped
    assert sorted(leads) == ["https://ab/1", "https://gh/1", "https://lv/1"]
    assert leads["https://gh/1"].text == "React and TypeScript" and leads["https://gh/1"].company == "Gh"
    assert leads["https://lv/1"].location == "Jakarta, Indonesia" and "- React" in leads["https://lv/1"].text
    assert leads["https://ab/1"].location == "Remote (Indonesia)"


def test_job_companies_adds_boards_and_rejects_bad_entries(monkeypatch):
    monkeypatch.setenv("JOB_COMPANIES", "greenhouse:acme, ashby:beta")
    assert jobs.company_boards()[-2:] == [("acme", "greenhouse", "acme"), ("beta", "ashby", "beta")]
    monkeypatch.setenv("JOB_COMPANIES", "workday:acme")
    with pytest.raises(ValueError, match="greenhouse:<board>"):
        jobs.company_boards()
