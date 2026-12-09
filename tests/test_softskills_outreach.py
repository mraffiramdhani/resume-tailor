"""Soft-skill evidence and outreach messages (offline: fake LLM, temp TAILOR_HOME)."""
import json

import pytest

from tailor.gaps import skill_gaps
from tailor.llm import LLM
from tailor.models import DocEntry, JobPosting, Profile, ResumeDoc, TBullet
from tailor.profile import assign_ids, save_profile
from tailor.softskills import SOFT_SKILLS, evidence, posting_soft_skills
from tailor.tailoring import job_context, match_report

PROFILE = assign_ids(Profile.model_validate({
    "name": "Jane Doe", "email": "jane@example.com", "skills": ["React"],
    "certifications": ["TOEFL iBT (English)"],
    "experience": [
        {"organization": "Acme", "title": "Frontend Developer",
         "bullets": [{"text": "Presented the redesign to stakeholders every sprint"},
                     {"text": "Great communicator and team player"},
                     {"text": "Debugged checkout crashes in React"}]},
        {"organization": "Clients", "title": "Freelance Web Developer",
         "bullets": [{"text": "Delivered website projects for three clients"}]},
    ],
}))
PRESENTED, ADJECTIVES, DEBUGGED = (b.id for b in PROFILE.experience[0].bullets)
(FREELANCE,) = (b.id for b in PROFILE.experience[1].bullets)
SKILL = {s.name: s for s in SOFT_SKILLS}
JD = JobPosting(title="Frontend Developer", company="Globex",
                must_have=["Strong communication skills", "Self-motivated", "Fluent English"],
                values=["Ownership"])


def test_soft_skills_are_shown_by_what_bullets_say_not_by_adjectives():
    assert [s.name for s in posting_soft_skills(JD)] == ["communication", "ownership", "self-management", "English"]
    assert [i for i, _ in evidence(PROFILE, SKILL["communication"])] == [PRESENTED]  # not the adjectives bullet
    assert [i for i, _ in evidence(PROFILE, SKILL["self-management"])] == [FREELANCE]  # via the freelance role
    assert [i for i, _ in evidence(PROFILE, SKILL["problem solving"])] == [DEBUGGED]
    assert evidence(PROFILE, SKILL["English"]) == [("profile", "English is mentioned in your profile")]
    assert evidence(PROFILE, SKILL["ownership"]) == []


def test_prompt_context_lists_soft_skill_evidence_and_forbids_claims_without_it():
    ctx = job_context(PROFILE, JD, None).split("SOFT SKILLS THE POSTING ASKS FOR", 1)[1]
    assert f"- communication: {PRESENTED}\n" in ctx
    assert "- ownership: no example in the profile - do not claim it" in ctx


def test_match_report_shows_which_bullet_demonstrates_each_soft_skill():
    resume = ResumeDoc(name="Jane Doe", experience=[DocEntry(source_id=PROFILE.experience[0].id, heading="Dev",
                                                             bullets=[TBullet(source_id=PRESENTED, text="Presented it")])])
    section = match_report(PROFILE, JD, resume)[0].split("## Soft skills", 1)[1]
    assert '| communication | OK "Presented it" |' in section
    assert "| self-management | ADD? not in this resume" in section
    assert "| ownership | GAP no bullet" in section
    assert "| English | OK English is mentioned in your profile |" in section


def test_skill_gaps_count_soft_skills_per_company():
    postings = [{"url": f"https://j/{i}", "title": "Frontend Developer", "company": c, "location": "",
                 "text": f"{c} wants strong communication and ownership."} for i, c in enumerate(["A", "B", "B"])]
    soft = {s.skill: s for s in skill_gaps(PROFILE, postings).soft}
    assert soft["communication"].companies == 2 and soft["communication"].shown_by.startswith("Presented")
    assert soft["ownership"].shown_by == "" and "ownership" in soft["ownership"].example


class FakeLLM(LLM):
    name = "fake"

    def __init__(self):
        super().__init__("fake-1")
        self.prompts: dict[str, str] = {}

    def complete(self, system, user, *, json_mode=False, max_tokens=8000, temperature=0.4):
        if "structured job posting" in system:
            return JD.model_dump_json()
        if "expert resume writer" in system:
            return json.dumps({"headline": "Frontend Developer", "summary": "Frontend developer.", "skills": ["React"],
                               "experience": [{"role_id": PROFILE.experience[0].id,
                                               "bullets": [{"source_id": PRESENTED, "text": "Presented the redesign"}]}]})
        if "cover letters" in system:
            return json.dumps({"greeting": "Dear Globex Hiring Team,", "paragraphs": ["One.", "Two."]})
        if "strict reviewer" in system:
            return json.dumps({"issues": []})
        if "outreach messages" in system:
            self.prompts["outreach"] = user
            return json.dumps({
                "connection_note": "Hi [Name], I'm a frontend developer applying for the Frontend Developer role. " * 3,
                "referral_message": "Hi [Name], I presented our redesign to stakeholders every sprint at Acme.",
                "follow_up_subject": "Frontend Developer application",
                "follow_up_email": "I cut load time 40% with Kubernetes at Acme. Best, Jane Doe"})
        raise AssertionError(system[:80])


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TAILOR_HOME", str(tmp_path))
    save_profile(PROFILE, tmp_path / "profile.yaml")
    return tmp_path


def test_outreach_messages_are_checked(home):
    from tailor import pipeline

    llm = FakeLLM()
    folder = pipeline.run(llm, jd_text="Frontend Developer at Globex " * 20, skip_research=True, log=lambda m: None)
    md = pipeline.reach_out(folder, llm, log=lambda m: None).read_text(encoding="utf-8")
    assert "SOFT SKILLS THE POSTING ASKS FOR" in llm.prompts["outreach"]
    note, referral, email = md.split("\n## ")[1:4]
    assert note.startswith("LinkedIn connection note (") and "LinkedIn cuts free-account notes at 200" in note
    assert "⚠" not in referral  # the [Name] placeholder is not a claim
    assert "Numbers not in your profile, the posting or the research: 40" in email
    assert "Names/tools not in your profile, the posting or the research: Kubernetes" in email
    assert json.loads((folder / "outreach.json").read_text(encoding="utf-8"))["follow_up_subject"]


def test_numbers_match_across_k_and_m_shorthand():
    from tailor.utils import numbers_in

    assert numbers_in("90K MAU, 90,000+ users, 1.2M rows, 1,200,000 rows, 2.5 years, 4k") == {
        "90000", "1200000", "2.5", "4000"}
