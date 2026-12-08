"""Interview prep: likely questions with STAR answers grounded in the profile, a pitch and a call checklist."""
from __future__ import annotations

from . import prompts
from .llm import LLM, structured
from .models import CompanyResearch, InterviewPrep, JobPosting, Profile, ResumeDoc
from .tailoring import job_context
from .utils import numbers_in

CHECKLIST = [
    "Join link, camera, microphone and screen sharing tested in the app the interview uses",
    "Quiet, well-lit room; plain background; notifications and other apps closed",
    "Laptop plugged in; phone hotspot ready as backup; interviewer's email or phone at hand",
    "This page, the job posting and your resume open on the side; water nearby",
    "Dressed as you would be on site; joining a few minutes early",
]
REMOTE_CHECKLIST = "Ready to describe your remote routine: how you share progress, ask for help and work across time zones"


def prepare(llm: LLM, profile: Profile, jd: JobPosting, research: CompanyResearch | None,
            resume: ResumeDoc | None = None, instructions: str = "") -> InterviewPrep:
    user = job_context(profile, jd, research)
    if resume:
        user += f"\n\nTAILORED RESUME (what the interviewers have read):\n{resume.plain_text()}"
    if instructions:
        user += f"\n\nADDITIONAL INSTRUCTIONS FROM CANDIDATE:\n{instructions}"
    return structured(llm, prompts.INTERVIEW_PREP, user, InterviewPrep, max_tokens=8000)


def check_prep(profile: Profile, prep: InterviewPrep, research: CompanyResearch | None = None
               ) -> dict[int, list[str]]:
    """Drops unknown source ids and returns warnings per question (0 = pitch, n = question n).
    Numbers may come from the research (company facts) and the cited bullets; when nothing is cited, from the
    whole profile. A profile number from an uncited item gets a softer warning than an invented one."""
    bullets = profile.bullet_index()
    in_profile = numbers_in(profile.all_text())
    in_research = numbers_in(research.model_dump_json() if research else "")
    warnings: dict[int, list[str]] = {}

    def numbers(text: str, cited: set[str]) -> list[str]:
        extra = numbers_in(text) - in_research - cited
        notes = []
        if invented := sorted(extra - in_profile):
            notes.append(f"Numbers not in your profile or the research - check before saying them: {', '.join(invented)}")
        if elsewhere := sorted(extra & in_profile):
            notes.append(f"Numbers from profile items this answer doesn't cite - make sure they belong to this story: "
                         f"{', '.join(elsewhere)}")
        return notes

    if notes := numbers(prep.pitch, in_profile):
        warnings[0] = notes
    for n, q in enumerate(prep.questions, 1):
        notes = []
        unknown = [i for i in q.source_ids if i not in bullets]
        if unknown:
            notes.append(f"Dropped unknown profile ids: {', '.join(unknown)}")
            q.source_ids = [i for i in q.source_ids if i in bullets]
        cited: set[str] = in_profile
        if q.source_ids:  # the cited bullets plus their role's name and dates ("in 2022 at Acme")
            cited = set().union(*(numbers_in(f"{r.organization} {r.title} {r.start} {r.end} {b.text}")
                                  for r, b in (bullets[i] for i in q.source_ids)))
        notes += numbers(q.star_text(), cited)
        if q.kind not in ("gap", "motivation") and not q.source_ids:
            notes.append("No profile evidence cited - make sure you have a real example before using this answer")
        if notes:
            warnings[n] = notes
    return warnings


def prep_md(prep: InterviewPrep, profile: Profile, jd: JobPosting, research: CompanyResearch | None,
            warnings: dict[int, list[str]]) -> str:
    bullets = profile.bullet_index()
    lines = [f"# Interview prep - {jd.title} @ {jd.company}\n", "## Tell me about yourself (about 60 seconds)\n",
             prep.pitch + "\n"]
    lines += [f"> ⚠ {w}\n" for w in warnings.get(0, [])]
    lines.append("## Questions they are likely to ask\n")
    for n, q in enumerate(prep.questions, 1):
        lines.append(f"### {n}. {q.question}\n")
        lines.append(f"_{q.kind}" + (f" - tests: {q.probes}_\n" if q.probes else "_\n"))
        lines += [f"- **{label}:** {text}" for label, text in
                  (("Situation", q.situation), ("Task", q.task), ("Action", q.action), ("Result", q.result)) if text]
        for i in q.source_ids:
            role, b = bullets[i]
            lines.append(f"- **From your profile** ({role.organization}): {b.text}")
        if q.tip:
            lines.append(f"- **Tip:** {q.tip}")
        lines += [f"\n> ⚠ {w}" for w in warnings.get(n, [])]
        lines.append("")
    if research and research.interview_questions:
        lines.append("## Questions to ask them\n")
        lines += [f"- {q}" for q in research.interview_questions]
        lines.append("")
    lines.append("## Online interview checklist\n")
    lines += [f"- [ ] {c}" for c in [*CHECKLIST, *([REMOTE_CHECKLIST] if jd.remote else [])]]
    return "\n".join(lines) + "\n"
