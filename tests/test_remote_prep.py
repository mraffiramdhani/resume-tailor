"""Remote-role handling and interview prep (offline: fake LLM, temp TAILOR_HOME)."""
import json

import pytest

from tailor.llm import LLM
from tailor.models import JobPosting, Profile, ResumeDoc
from tailor.profile import assign_ids, save_profile
from tailor.tailoring import job_context, match_report, remote_evidence

PROFILE = assign_ids(Profile.model_validate({
    "name": "Jane Doe", "location": "Berlin", "skills": ["Python", "Spark", "SQL"],
    "experience": [
        {"organization": "Acme", "title": "Data Engineer", "location": "Remote", "start": "2021", "end": "2024",
         "bullets": [{"text": "Cut pipeline runtime 60% by migrating ETL to Spark"},
                     {"text": "Built AWS data lake used by 40 analysts"}]},
        {"organization": "Beta GmbH", "title": "Analyst", "location": "Berlin", "start": "2019", "end": "2021",
         "bullets": [{"text": "Maintained an open-source Spark connector"}, {"text": "Wrote SQL reports"}]},
    ],
}))
ACME, BETA = PROFILE.experience


@pytest.mark.parametrize(("location", "remote"), [
    ("Remote (EU)", True), ("Anywhere", True), ("Hybrid - remote 2 days a week", False), ("Berlin", False)])
def test_remote_postings_are_recognised_from_location(location, remote):
    assert JobPosting(title="Engineer", company="X", location=location).remote is remote


def test_remote_evidence_lists_remote_roles_and_bullets():
    assert [i for i, _ in remote_evidence(PROFILE)] == [ACME.id, BETA.bullets[0].id]


def test_remote_job_context_lists_evidence_or_forbids_the_claim():
    office = JobPosting(title="Engineer", company="X", location="Berlin")
    remote = JobPosting(title="Engineer", company="X", remote=True)
    assert "REMOTE WORK EVIDENCE" not in job_context(PROFILE, office, None)
    ctx = job_context(PROFILE, remote, None)
    assert f"- {ACME.id}: role: Data Engineer at Acme (Remote)" in ctx
    assert f"- {BETA.bullets[0].id}: bullet:" in ctx
    nobody = Profile(name="No Remote", experience=[ACME.model_copy(update={"location": "Berlin", "bullets": []})])
    assert "(none - do not claim remote experience)" in job_context(nobody, remote, None)


def test_match_report_shows_which_remote_evidence_made_it_in():
    from tailor.models import DocEntry, TBullet

    resume = ResumeDoc(name="Jane Doe", experience=[DocEntry(source_id=ACME.id, heading="Data Engineer", bullets=[
        TBullet(source_id=ACME.bullets[0].id, text="Cut ETL runtime 60% with Spark")])])
    report, _ = match_report(PROFILE, JobPosting(title="Engineer", company="X", remote=True), resume)
    section = report.split("## Remote work", 1)[1]
    assert "Data Engineer at Acme (Remote) | yes" in section
    assert "open-source Spark connector\" | ADD? no" in section
    office, _ = match_report(PROFILE, JobPosting(title="Engineer", company="X"), resume)
    assert "## Remote work" not in office


class FakeLLM(LLM):
    name = "fake"

    def __init__(self):
        super().__init__("fake-1")
        self.prompts: dict[str, str] = {}

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4):
        a1, a2 = (b.id for b in ACME.bullets)
        if "structured job posting" in system:
            return json.dumps({"title": "Data Engineer", "company": "Globex", "location": "Remote (EU)",
                               "must_have": ["Spark", "Kubernetes"], "values": ["ownership"]})
        if "expert resume writer" in system:
            self.prompts["resume"] = user
            return json.dumps({"headline": "Data Engineer", "summary": "Remote data engineer.", "skills": ["Spark"],
                               "experience": [{"role_id": ACME.id, "bullets": [{"source_id": a1, "text": "Cut ETL 60%"}]}]})
        if "cover letters" in system:
            self.prompts["letter"] = user
            return json.dumps({"greeting": "Dear Globex Hiring Team,", "paragraphs": ["One.", "Two."]})
        if "job interviews" in system:
            self.prompts["prep"] = user
            return json.dumps({"pitch": "I build data pipelines, most recently at Acme.", "questions": [
                {"question": "Tell us about a pipeline you sped up.", "kind": "technical", "probes": "Spark",
                 "source_ids": [a1], "situation": "In 2021 at Acme the nightly ETL was slow.",
                 "task": "Make it finish before the morning reports.", "action": "Migrated it to Spark.",
                 "result": "Runtime fell 60%."},
                {"question": "Who used your data lake?", "kind": "behavioral", "source_ids": [a2, "bogus-id"],
                 "action": "Onboarded the analysts.", "result": "Over 45 analysts used it once ETL ran 60% faster."},
                {"question": "How do you run Kubernetes in production?", "kind": "gap", "probes": "Kubernetes",
                 "tip": "Say you have not run it; point to the Spark migration as proof you learn platforms fast."},
                {"question": "How do you keep a remote team informed?", "kind": "remote", "probes": "remote work",
                 "action": "Wrote weekly async updates."},
            ]})
        if "strict reviewer" in system:
            return json.dumps({"issues": []})
        raise AssertionError(system[:80])


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TAILOR_HOME", str(tmp_path))
    save_profile(PROFILE, tmp_path / "profile.yaml")
    return tmp_path


def test_remote_application_and_interview_prep(home):
    from tailor import pipeline

    llm = FakeLLM()
    folder = pipeline.run(llm, jd_text="Data Engineer at Globex, fully remote " * 20, skip_research=True,
                          log=lambda m: None)
    assert "REMOTE WORK EVIDENCE" in llm.prompts["resume"] and "REMOTE WORK EVIDENCE" in llm.prompts["letter"]
    assert "## Remote work" in (folder / "match_report.md").read_text(encoding="utf-8")

    md = pipeline.interview_prep(folder, llm, log=lambda m: None).read_text(encoding="utf-8")
    assert "TAILORED RESUME" in llm.prompts["prep"] and "REMOTE WORK EVIDENCE" in llm.prompts["prep"]
    q1, q2, q3, q4 = md.split("### ")[1:5]
    # STAR notes with the cited bullet quoted; role dates may be mentioned
    assert "**Situation:** In 2021 at Acme" in q1 and f"({ACME.organization}): {ACME.bullets[0].text}" in q1
    assert "⚠" not in q1
    # unknown id dropped; an invented number and a number from an uncited bullet are told apart
    assert "Dropped unknown profile ids: bogus-id" in q2
    assert "not in your profile or the research - check before saying them: 45\n" in q2
    assert "doesn't cite - make sure they belong to this story: 60\n" in q2
    assert ACME.bullets[1].text in q2
    # gaps get an honest tip, no evidence warning
    assert "**Tip:** Say you have not run it" in q3 and "⚠" not in q3
    # an answer without cited evidence is flagged
    assert "No profile evidence cited" in q4
    assert "## Online interview checklist" in md and "remote routine" in md
    saved = json.loads((folder / "interview_prep.json").read_text(encoding="utf-8"))
    assert saved["questions"][1]["source_ids"] == [ACME.bullets[1].id]
