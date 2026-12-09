"""Offline end-to-end test using a fake LLM (no API keys / network needed)."""
import json

import pytest

from tailor.llm import LLM
from tailor.models import Profile
from tailor.profile import assign_ids, save_profile

PROFILE = assign_ids(Profile.model_validate({
    "name": "Jane Doe", "email": "jane@example.com", "location": "Berlin",
    "links": ["github.com/jane"],
    "skills": ["Python", "Spark", "AWS", "SQL"],
    "experience": [{
        "organization": "Acme", "title": "Data Engineer", "start": "2021", "end": "2024",
        "bullets": [{"text": "Cut pipeline runtime 60% by migrating ETL to Spark", "skills": ["Spark"]},
                    {"text": "Built AWS data lake used by 40 analysts", "skills": ["AWS"]}],
    }],
    "education": [{"institution": "TU Berlin", "degree": "BSc Computer Science", "end": "2020"}],
}))


class FakeLLM(LLM):
    name = "fake"

    def __init__(self):
        super().__init__("fake-1")

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4):
        if "structured job posting" in system:
            return json.dumps({"title": "Senior Data Engineer", "company": "Globex",
                               "must_have": ["Python", "Spark", "Kubernetes"], "keywords": ["ETL", "AWS"]})
        if "expert resume writer" in system:
            rid = PROFILE.experience[0].id
            return "```json\n" + json.dumps({
                "headline": "Senior Data Engineer", "summary": "Data engineer with Spark and AWS depth.",
                "skills": ["Spark", "Python", "AWS", "Kubernetes"],
                "experience": [{"role_id": rid, "bullets": [
                    {"source_id": f"{rid}-b1", "text": "Reduced ETL runtime 60% by migrating to Spark"},
                    {"source_id": f"{rid}-b2", "text": "Built an AWS data lake serving 45 analysts"},
                    {"source_id": "bogus", "text": "Led a team of 10"}]}],
                "rationale": "test"}) + "\n```"
        if "cover letters" in system:
            return json.dumps({"greeting": "Dear Globex Hiring Team,",
                               "paragraphs": ["Para one \u2013 with unicode \u201cquotes\u201d.", "Para two."]})
        if "strict reviewer" in system:
            return json.dumps({"issues": []})
        raise AssertionError(system[:80])


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TAILOR_HOME", str(tmp_path))
    save_profile(PROFILE, tmp_path / "profile.yaml")
    return tmp_path


def test_full_pipeline(home):
    from tailor import pipeline, store

    folder = pipeline.run(FakeLLM(), jd_text="Senior Data Engineer at Globex " * 20, skip_research=True,
                          log=lambda m: None)
    for f in ["resume.pdf", "resume.docx", "cover_letter.pdf", "cover_letter.docx", "review.md", "match_report.md"]:
        assert (folder / f).exists() and (folder / f).stat().st_size > 0, f

    resume = json.loads((folder / "resume.json").read_text(encoding="utf-8"))
    # bogus bullet dropped, employer/dates come from profile
    assert len(resume["experience"][0]["bullets"]) == 2
    assert resume["experience"][0]["subheading"] == "Acme"

    review = (folder / "review.md").read_text(encoding="utf-8")
    assert "45" in review            # fabricated metric caught
    assert "Kubernetes" in review    # unsupported skill flagged
    assert "bogus" in review or "without valid source" in review

    report = (folder / "match_report.md").read_text(encoding="utf-8")
    assert "Kubernetes" in report
    assert store.list_apps()[0]["company"] == "Globex"


def test_tailor_saved_job_posting(home):
    from tailor import pipeline, store
    from tailor.models import JobLead

    store.save_jobs([JobLead(url="https://jobs.example.com/1", title="Senior Data Engineer", company="Globex",
                             text="Senior Data Engineer at Globex " * 20)])
    job_id = store.list_jobs()[0]["id"]

    folder = pipeline.run_job(FakeLLM(), job_id, skip_research=True, log=lambda m: None)

    assert (folder / "resume.pdf").exists()
    job = store.get_job(job_id)
    assert job["status"] == "tailored" and job["app_id"] == folder.name
    assert store.list_jobs() == []  # no longer offered
    assert store.list_apps()[0]["url"] == "https://jobs.example.com/1"


def test_applications_whose_folder_was_deleted_are_skipped(home):
    import shutil

    from tailor import pipeline, store

    kept = pipeline.run(FakeLLM(), jd_text="Senior Data Engineer at Globex " * 20, skip_research=True,
                        log=lambda m: None)
    gone = pipeline.run(FakeLLM(), jd_text="Senior Data Engineer at Globex " * 20, skip_research=True,
                        log=lambda m: None)
    shutil.rmtree(gone)
    assert [a["id"] for a in store.list_apps()] == [kept.name]


def test_profile_warnings_name_missing_online_presence():
    from tailor.profile import profile_warnings

    bare = Profile(name="No Links", email="a@b.c")
    assert [w.split(" - ")[0] for w in profile_warnings(bare)] == [
        "No LinkedIn link", "No GitHub/GitLab link", "No portfolio or personal site"]
    full = bare.model_copy(update={"links": ["https://www.linkedin.com/in/x", "github.com/x", "https://x.dev"]})
    assert profile_warnings(full) == []
    assert profile_warnings(full.model_copy(update={"email": ""}))[0].startswith("No email address")
