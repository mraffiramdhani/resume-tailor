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
