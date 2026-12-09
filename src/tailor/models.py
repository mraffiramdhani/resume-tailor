"""Pydantic data models shared by every stage."""
from __future__ import annotations

import re

from pydantic import BaseModel, Field, model_validator

REMOTE_LOCATION = re.compile(r"\b(remote|anywhere|work from home|wfh)\b", re.IGNORECASE)


# ---------- Master profile (your single source of truth) ----------
class Bullet(BaseModel):
    id: str = ""
    text: str
    skills: list[str] = Field(default_factory=list)


class Role(BaseModel):
    id: str = ""
    organization: str
    title: str = ""
    location: str = ""
    start: str = ""
    end: str = ""
    bullets: list[Bullet] = Field(default_factory=list)


class Education(BaseModel):
    institution: str
    degree: str = ""
    location: str = ""
    start: str = ""
    end: str = ""
    details: list[str] = Field(default_factory=list)


class Profile(BaseModel):
    name: str
    email: str = ""
    phone: str = ""
    location: str = ""
    links: list[str] = Field(default_factory=list)
    headline: str = ""
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    experience: list[Role] = Field(default_factory=list)
    projects: list[Role] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    extra_notes: str = Field(
        default="",
        description="Facts not on the resume that the writer may use (achievements, motivations, etc.)",
    )

    def roles(self) -> list[Role]:
        return [*self.experience, *self.projects]

    def bullet_index(self) -> dict[str, tuple[Role, Bullet]]:
        return {b.id: (r, b) for r in self.roles() for b in r.bullets}

    def all_text(self) -> str:
        return self.model_dump_json()


# ---------- Job posting ----------
class JobPosting(BaseModel):
    title: str
    company: str
    company_url: str = ""
    location: str = ""
    seniority: str = ""
    summary: str = ""
    must_have: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list, description="ATS keywords / exact phrases")
    values: list[str] = Field(default_factory=list, description="culture / values language")
    hiring_manager: str = ""
    remote: bool = Field(default=False, description="True only if the role can be done fully remotely")

    @model_validator(mode="after")
    def _remote_from_location(self) -> JobPosting:
        """'Remote (EU)' as location is enough; also upgrades postings saved before the field existed."""
        if not self.remote and REMOTE_LOCATION.search(self.location) and "hybrid" not in self.location.lower():
            self.remote = True
        return self


# ---------- Company research ----------
class Source(BaseModel):
    title: str = ""
    url: str


class CompanyResearch(BaseModel):
    company: str
    website: str = ""
    overview: str = ""
    products: list[str] = Field(default_factory=list)
    recent_news: list[str] = Field(default_factory=list)
    culture_values: list[str] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)
    challenges_or_priorities: list[str] = Field(default_factory=list)
    talking_points: list[str] = Field(
        default_factory=list, description="Ways the candidate can connect to the company"
    )
    interview_questions: list[str] = Field(default_factory=list, description="Smart questions to ask them")
    unverified: list[str] = Field(
        default_factory=list, description="Claims dropped because no source supported them")
    sources: list[Source] = Field(default_factory=list)


# ---------- LLM tailoring output (references profile ids only) ----------
class TBullet(BaseModel):
    source_id: str = Field(description="id of the profile bullet this is derived from")
    text: str


class TSection(BaseModel):
    role_id: str = Field(description="id of the profile role/project")
    bullets: list[TBullet]


class TailorOutput(BaseModel):
    headline: str
    summary: str
    skills: list[str]
    experience: list[TSection]
    projects: list[TSection] = Field(default_factory=list)
    rationale: str = Field(default="", description="Short explanation of the choices made")


# ---------- Final documents (what gets exported / edited) ----------
class DocEntry(BaseModel):
    source_id: str = ""
    heading: str
    subheading: str = ""
    dates: str = ""
    location: str = ""
    bullets: list[TBullet] = Field(default_factory=list)


class ResumeDoc(BaseModel):
    name: str
    contact: list[str] = Field(default_factory=list)
    headline: str = ""
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    experience: list[DocEntry] = Field(default_factory=list)
    projects: list[DocEntry] = Field(default_factory=list)
    education: list[DocEntry] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)

    def plain_text(self) -> str:
        parts = [self.headline, self.summary, ", ".join(self.skills), *self.certifications]
        for e in [*self.experience, *self.projects, *self.education]:
            parts += [e.heading, e.subheading, *(b.text for b in e.bullets)]
        return "\n".join(p for p in parts if p)


class CoverLetter(BaseModel):
    greeting: str
    paragraphs: list[str]
    closing: str = "Sincerely,"

    def plain_text(self) -> str:
        return "\n\n".join([self.greeting, *self.paragraphs, self.closing])


class ReviewIssue(BaseModel):
    severity: str = Field(description="error | warning | info")
    location: str = ""
    message: str


class Review(BaseModel):
    issues: list[ReviewIssue] = Field(default_factory=list)


# ---------- Interview prep (`tailor prep`) ----------
class PrepQuestion(BaseModel):
    question: str
    kind: str = Field(description="technical | behavioral | remote | motivation | gap")
    probes: str = Field(default="", description="The posting requirement or value this question tests")
    source_ids: list[str] = Field(default_factory=list, description="ids of the profile bullets the answer draws on")
    situation: str = ""
    task: str = ""
    action: str = ""
    result: str = ""
    tip: str = Field(default="", description="Delivery advice; for gaps, how to answer honestly")

    def star_text(self) -> str:
        return " ".join((self.situation, self.task, self.action, self.result, self.tip))


class InterviewPrep(BaseModel):
    pitch: str = Field(description="First-person answer to 'Tell me about yourself' for this role")
    questions: list[PrepQuestion] = Field(default_factory=list)


# ---------- Outreach (`tailor reach`) ----------
class Outreach(BaseModel):
    connection_note: str = Field(description="LinkedIn connection request note, at most 200 characters")
    referral_message: str = Field(description="Message to someone at the company about the role / a referral")
    follow_up_subject: str = ""
    follow_up_email: str = Field(description="Short email to the hiring manager after applying")


# ---------- Job discovery (`tailor find`) ----------
class JobLead(BaseModel):
    url: str
    title: str
    company: str = ""
    location: str = ""
    source: str = ""
    text: str = Field(default="", description="Full posting text; empty until the posting is downloaded")
    score: float = 0
    matched: list[str] = Field(default_factory=list, description="Profile skills the posting mentions")
    fit: float | None = None
    fit_reason: str = ""


class JobFit(BaseModel):
    index: int = Field(description="Number of the posting being judged")
    fit: int = Field(description="0-100: how well the candidate's actual profile fits this posting")
    reason: str = Field(description="One short sentence explaining the score")
    dealbreakers: list[str] = Field(default_factory=list, description="Hard requirements the candidate clearly misses")


class JobFitList(BaseModel):
    items: list[JobFit] = Field(default_factory=list)
