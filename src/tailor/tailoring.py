"""Resume + cover letter generation, assembly and truthfulness checks."""
from __future__ import annotations

from datetime import date

from . import prompts
from .llm import LLM, structured
from .models import (
    CompanyResearch, CoverLetter, DocEntry, JobPosting, Profile, ResumeDoc, Review, ReviewIssue, TailorOutput,
)
from .profile import profile_for_prompt
from .utils import numbers_in


def _context(profile: Profile, jd: JobPosting, research: CompanyResearch | None) -> str:
    return (
        f"JOB POSTING:\n{jd.model_dump_json(indent=1)}\n\n"
        f"COMPANY RESEARCH:\n{research.model_dump_json(indent=1) if research else '(none)'}\n\n"
        f"CANDIDATE PROFILE (source of truth):\n{profile_for_prompt(profile)}"
    )


def _dates(start: str, end: str) -> str:
    return " - ".join(x for x in (start, end) if x)


# ---------------- Resume ----------------
def tailor_resume(llm: LLM, profile: Profile, jd: JobPosting, research: CompanyResearch | None,
                  instructions: str = "") -> tuple[ResumeDoc, TailorOutput]:
    user = _context(profile, jd, research)
    if instructions:
        user += f"\n\nADDITIONAL INSTRUCTIONS FROM CANDIDATE:\n{instructions}"
    out = structured(llm, prompts.TAILOR_RESUME, user, TailorOutput, max_tokens=8000)
    return assemble_resume(profile, out), out


def assemble_resume(profile: Profile, out: TailorOutput) -> ResumeDoc:
    """Build the final document deterministically from profile facts + LLM wording.
    Employers, titles, dates and education always come from the profile, never the LLM."""
    roles = {r.id: r for r in profile.roles()}
    bullets = profile.bullet_index()

    def entries(sections) -> list[DocEntry]:
        res = []
        for s in sections:
            role = roles.get(s.role_id)
            if not role:
                continue
            keep = [b for b in s.bullets if b.source_id in bullets]
            res.append(DocEntry(
                source_id=role.id, heading=role.title or role.organization,
                subheading=role.organization if role.title else "",
                dates=_dates(role.start, role.end), location=role.location, bullets=keep,
            ))
        return res

    contact = [x for x in (profile.email, profile.phone, profile.location, *profile.links) if x]
    return ResumeDoc(
        name=profile.name, contact=contact, headline=out.headline, summary=out.summary, skills=out.skills,
        experience=entries(out.experience), projects=entries(out.projects),
        education=[
            DocEntry(heading=e.degree or e.institution, subheading=e.institution if e.degree else "",
                     dates=_dates(e.start, e.end), location=e.location)
            for e in profile.education
        ],
        certifications=profile.certifications,
    )


# ---------------- Cover letter ----------------
def write_cover_letter(llm: LLM, profile: Profile, jd: JobPosting, research: CompanyResearch | None,
                       resume: ResumeDoc | None = None, instructions: str = "") -> CoverLetter:
    user = _context(profile, jd, research)
    if resume:
        user += f"\n\nTAILORED RESUME (for consistency):\n{resume.plain_text()}"
    if instructions:
        user += f"\n\nADDITIONAL INSTRUCTIONS FROM CANDIDATE:\n{instructions}"
    return structured(llm, prompts.COVER_LETTER, user, CoverLetter, temperature=0.6)


# ---------------- Checks ----------------
def rule_checks(profile: Profile, out: TailorOutput | None, resume: ResumeDoc, letter: CoverLetter | None
                ) -> list[ReviewIssue]:
    issues: list[ReviewIssue] = []
    bullets = profile.bullet_index()
    role_ids = {r.id for r in profile.roles()}
    corpus = profile.all_text().lower()

    if out:
        for s in [*out.experience, *out.projects]:
            if s.role_id not in role_ids:
                issues.append(ReviewIssue(severity="error", location=s.role_id,
                                          message="Unknown role id from model - section dropped."))
            for b in s.bullets:
                if b.source_id not in bullets:
                    issues.append(ReviewIssue(severity="error", location=s.role_id,
                                              message=f"Bullet without valid source dropped: '{b.text[:80]}'"))
                elif bullets[b.source_id][0].id != s.role_id:
                    issues.append(ReviewIssue(severity="warning", location=s.role_id,
                                              message=f"Bullet {b.source_id} moved from another role."))

    for e in [*resume.experience, *resume.projects]:
        for i, b in enumerate(e.bullets, 1):
            src = bullets.get(b.source_id)
            if src:
                extra = numbers_in(b.text) - numbers_in(src[1].text)
                if extra:
                    issues.append(ReviewIssue(
                        severity="error", location=f"resume > {e.subheading or e.heading} > bullet {i}",
                        message=f"Numbers not in source bullet: {', '.join(sorted(extra))}"))

    for sk in resume.skills:
        if sk.lower() not in corpus:
            issues.append(ReviewIssue(severity="warning", location="resume > skills",
                                      message=f"Skill '{sk}' not found verbatim in profile - verify."))

    if letter:
        extra = numbers_in(letter.plain_text()) - numbers_in(profile.all_text())
        extra -= {str(date.today().year)}
        if extra:
            issues.append(ReviewIssue(severity="warning", location="cover letter",
                                      message=f"Numbers not found in profile: {', '.join(sorted(extra))}"))
    return issues


def llm_review(llm: LLM, profile: Profile, jd: JobPosting, resume: ResumeDoc, letter: CoverLetter | None
               ) -> list[ReviewIssue]:
    user = (
        f"PROFILE:\n{profile_for_prompt(profile)}\n\nJOB:\n{jd.model_dump_json(indent=1)}\n\n"
        f"TAILORED RESUME:\n{resume.model_dump_json(indent=1)}\n\n"
        f"COVER LETTER:\n{letter.plain_text() if letter else '(none)'}"
    )
    return structured(llm, prompts.REVIEW, user, Review, temperature=0).issues


def match_report(profile: Profile, jd: JobPosting, resume: ResumeDoc) -> tuple[str, float]:
    text = resume.plain_text().lower()
    corpus = profile.all_text().lower()

    def status(term: str) -> str:
        t = term.lower()
        if t in text:
            return "covered"
        return "in profile, not in resume" if t in corpus else "gap"

    lines = [f"# Match report - {jd.title} @ {jd.company}\n"]
    must = [(t, status(t)) for t in jd.must_have]
    covered = sum(1 for _, s in must if s == "covered")
    score = covered / len(must) * 100 if must else 100.0
    kw = [(t, status(t)) for t in dict.fromkeys(jd.keywords)]
    kw_cov = sum(1 for _, s in kw if s == "covered")
    lines.append(f"**Must-have literal coverage:** {covered}/{len(must)} ({score:.0f}%)  ")
    lines.append(f"**ATS keyword coverage:** {kw_cov}/{len(kw)}\n")
    lines.append("_Literal matching is strict; long requirement sentences rarely match verbatim._\n")
    for title, rows in (("Must have", must), ("Nice to have", [(t, status(t)) for t in jd.nice_to_have]),
                        ("ATS keywords", kw)):
        lines.append(f"## {title}\n| Item | Status |\n|---|---|")
        icon = {"covered": "OK", "in profile, not in resume": "ADD?", "gap": "GAP"}
        lines += [f"| {t} | {icon[s]} {s} |" for t, s in rows] or ["| - | - |"]
        lines.append("")
    return "\n".join(lines), score


def issues_md(issues: list[ReviewIssue]) -> str:
    if not issues:
        return "# Review\n\nNo issues found."
    order = {"error": 0, "warning": 1, "info": 2}
    rows = sorted(issues, key=lambda i: order.get(i.severity, 3))
    return "# Review\n\n" + "\n".join(f"- **{i.severity.upper()}** [{i.location}] {i.message}" for i in rows)
