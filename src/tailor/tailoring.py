"""Resume + cover letter generation, assembly and truthfulness checks."""
from __future__ import annotations

import re
from datetime import date

from . import prompts
from .llm import LLM, structured
from .models import (
    CompanyResearch,
    CoverLetter,
    DocEntry,
    JobPosting,
    Profile,
    ResumeDoc,
    Review,
    ReviewIssue,
    TailorOutput,
)
from .profile import profile_for_prompt
from .softskills import evidence as soft_evidence, posting_soft_skills
from .utils import numbers_in

VENDOR = re.compile(r"^(apache|amazon|google|microsoft|ms|aws)\s+", re.IGNORECASE)
CAP = re.compile(r"\b[A-Z][A-Za-z0-9+#.]*")
# A role counts as remote work when its location/employer/title says so; a bullet when its text does.
REMOTE_ROLE = re.compile(r"\b(remote|freelanc\w*|self-employed|work from home)\b", re.IGNORECASE)
REMOTE_WORK = re.compile(
    r"\b(remote(?:ly)?|distributed (?:team|engineering team|company|organi[sz]ation)s?|async(?:hronous(?:ly)?)?|"
    r"time ?zones?|freelanc\w*|open[- ]source|work(?:ed|ing)? from home|slack|zoom|discord)\b", re.IGNORECASE)


def filter_skills(profile: Profile, skills: list[str]) -> tuple[list[str], list[str]]:
    """Keep only skills the profile actually evidences; returns (kept, dropped)."""
    corpus = profile.all_text().lower()
    kept = [s for s in dict.fromkeys(skills) if skill_supported(s, corpus)]
    dropped = [s for s in dict.fromkeys(skills) if s not in kept]
    return kept, dropped


def skill_supported(skill: str, corpus: str) -> bool:
    """'Apache Spark' counts if 'spark' appears; 'AWS (S3, Glue)' needs 'aws'."""
    core = re.sub(r"\(.*?\)", "", skill).strip()
    for raw in re.split(r"[,/&]|\band\b", core):
        part = VENDOR.sub("", raw.strip())
        if len(part) > 1 and part.lower() in corpus:
            return True
    return False


def unsupported_terms(text: str, corpus: str) -> set[str]:
    """Capitalised / acronym tokens that never appear in the source material.
    Cheap detector for invented tools and product names (S3, Glue, Airflow...)."""
    found = set()
    for m in CAP.finditer(text):
        token = m.group(0).rstrip(".")
        before = text[: m.start()].rstrip()
        if len(token) < 2 or not before or before[-1] in ".!?:;\n\"'":  # skip sentence-initial caps
            continue
        if token.lower() not in corpus:
            found.add(token)
    return found


def remote_evidence(profile: Profile) -> list[tuple[str, str]]:
    """(id, description) of profile roles and bullets that show remote, async, freelance or open-source work.
    A remote role is listed once; its bullets are only listed when they say so themselves."""
    found = []
    for role in profile.roles():
        if REMOTE_ROLE.search(f"{role.organization}, {role.title}, {role.location}"):
            found.append((role.id, f"role: {role.title or role.organization} at {role.organization}"
                                   f"{f' ({role.location})' if role.location else ''}"))
        found += [(b.id, f'bullet: "{b.text}"') for b in role.bullets if REMOTE_WORK.search(b.text)]
    return found


def job_context(profile: Profile, jd: JobPosting, research: CompanyResearch | None) -> str:
    ctx = (
        f"JOB POSTING:\n{jd.model_dump_json(indent=1)}\n\n"
        f"COMPANY RESEARCH:\n{research.model_dump_json(indent=1) if research else '(none)'}\n\n"
        f"CANDIDATE PROFILE (source of truth):\n{profile_for_prompt(profile)}"
    )
    if jd.remote:
        ev = remote_evidence(profile)
        ctx += "\n\nREMOTE WORK EVIDENCE (profile ids; the job is remote):\n" + (
            "\n".join(f"- {i}: {desc}" for i, desc in ev) or "(none - do not claim remote experience)")
    asked = posting_soft_skills(jd)
    if asked:
        rows = []
        for skill in asked:
            ids = [i for i, _ in soft_evidence(profile, skill)]
            rows.append(f"- {skill.name}: {', '.join(ids[:8]) if ids else 'no example in the profile - do not claim it'}")
        ctx += "\n\nSOFT SKILLS THE POSTING ASKS FOR (profile ids that show each):\n" + "\n".join(rows)
    return ctx


def _dates(start: str, end: str) -> str:
    return " - ".join(x for x in (start, end) if x)


# ---------------- Resume ----------------
def tailor_resume(llm: LLM, profile: Profile, jd: JobPosting, research: CompanyResearch | None,
                  instructions: str = "") -> tuple[ResumeDoc, TailorOutput]:
    user = job_context(profile, jd, research)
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

    kept_skills, _ = filter_skills(profile, out.skills)

    contact = [x for x in (profile.email, profile.phone, profile.location, *profile.links) if x]
    return ResumeDoc(
        name=profile.name, contact=contact, headline=out.headline, summary=out.summary, skills=kept_skills,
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
    user = job_context(profile, jd, research)
    if resume:
        user += f"\n\nTAILORED RESUME (for consistency):\n{resume.plain_text()}"
    if instructions:
        user += f"\n\nADDITIONAL INSTRUCTIONS FROM CANDIDATE:\n{instructions}"
    return structured(llm, prompts.COVER_LETTER, user, CoverLetter, temperature=0.6)


# ---------------- Checks ----------------
def rule_checks(profile: Profile, out: TailorOutput | None, resume: ResumeDoc, letter: CoverLetter | None,
                research: CompanyResearch | None = None) -> list[ReviewIssue]:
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

    _, dropped = filter_skills(profile, out.skills) if out else ([], [])
    if dropped:
        issues.append(ReviewIssue(severity="info", location="resume > skills",
                                  message=f"Dropped skills not evidenced in the profile: {', '.join(dropped)}"))

    for e in [*resume.experience, *resume.projects]:
        for i, b in enumerate(e.bullets, 1):
            loc = f"resume > {e.subheading or e.heading} > bullet {i}"
            src = bullets.get(b.source_id)
            if src is None:
                issues.append(ReviewIssue(
                    severity="info", location=loc,
                    message="Hand-written bullet (no profile source) - cannot be auto-checked."))
                if not unsupported_terms(b.text, corpus + " " + (research.model_dump_json().lower() if research else "")):
                    continue
            if src:
                extra = numbers_in(b.text) - numbers_in(src[1].text)
                if extra:
                    issues.append(ReviewIssue(severity="error", location=loc,
                                              message=f"Numbers not in source bullet: {', '.join(sorted(extra))}"))
                allowed = corpus + " " + (research.model_dump_json().lower() if research else "")
                invented = unsupported_terms(b.text, allowed) - unsupported_terms(src[1].text, allowed)
                if invented:
                    issues.append(ReviewIssue(severity="error", location=loc,
                                              message=f"Names/tools that are not in profile or research: "
                                                      f"{', '.join(sorted(invented))}"))

    if letter:
        research_corpus = corpus + " " + (research.model_dump_json().lower() if research else "")
        text = " ".join(letter.paragraphs)  # greeting/closing are form, not claims
        extra = numbers_in(text) - numbers_in(profile.all_text())
        extra -= {str(date.today().year)}
        if extra:
            in_research = numbers_in(research.model_dump_json() if research else "")
            invented = extra - in_research
            if invented:
                issues.append(ReviewIssue(severity="error", location="cover letter",
                                          message=f"Numbers claiming impact but absent from profile and research: "
                                                  f"{', '.join(sorted(invented))}"))
            loose = extra & in_research
            if loose:
                issues.append(ReviewIssue(severity="warning", location="cover letter",
                                          message=f"Company numbers - double-check the source: {', '.join(sorted(loose))}"))
        invented = unsupported_terms(text, research_corpus)
        if invented:
            issues.append(ReviewIssue(severity="error", location="cover letter",
                                      message=f"Names/tools not found in profile or research: "
                                              f"{', '.join(sorted(invented))}"))
    return issues


def llm_review(llm: LLM, profile: Profile, jd: JobPosting, resume: ResumeDoc, letter: CoverLetter | None
               ) -> list[ReviewIssue]:
    user = (
        f"PROFILE:\n{profile_for_prompt(profile)}\n\nJOB:\n{jd.model_dump_json(indent=1)}\n\n"
        f"TAILORED RESUME:\n{resume.model_dump_json(indent=1)}\n\n"
        f"COVER LETTER:\n{letter.plain_text() if letter else '(none)'}"
    )
    return structured(llm, prompts.REVIEW, user, Review, temperature=0).issues


STOPWORDS = {
    "the", "and", "with", "for", "our", "you", "your", "will", "would", "can", "a", "an", "of", "to", "in", "on", "or",
    "as", "be", "is", "are", "was", "were", "that", "this", "these", "those", "their", "them", "they", "we", "us", "it",
    "its", "at", "from", "by", "using", "use", "used", "strong", "experience", "years", "year", "plus", "nice", "have",
    "has", "had", "include", "including", "work", "working", "role", "team", "teams", "able", "ability", "deep", "good",
    "great", "solid", "hands", "proven", "etc", "must", "should", "ideally", "preferred", "required", "requirements",
    "responsibilities", "you'll", "we're", "candidate", "someone", "who", "what", "when", "where", "why", "how", "more",
    "most", "other", "others", "new", "well", "both", "each", "any", "all", "not", "no", "if", "then", "than", "while",
    "about", "across", "also", "just", "like", "make", "making", "take", "taking", "get",
}


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#.]{3,}", text.lower()) if w not in STOPWORDS}


def _match(requirement: str, resume_text: str, corpus: str) -> tuple[str, float, list[str]]:
    """Requirements are sentences, so score by how much of their vocabulary the resume covers."""
    terms = _terms(requirement)
    if not terms:
        t = requirement.lower().strip()
        hit = t in resume_text
        return ("covered" if hit else "gap"), 1.0 if hit else 0.0, []
    found = sorted(t for t in terms if t in resume_text)
    frac = len(found) / len(terms)
    if frac >= 0.6:
        return "covered", frac, found
    if frac >= 0.3 or any(t in corpus for t in terms):
        return "partial", frac, found
    return "gap", frac, found


def match_report(profile: Profile, jd: JobPosting, resume: ResumeDoc) -> tuple[str, float]:
    text = resume.plain_text().lower()
    corpus = profile.all_text().lower()

    def kw_status(term: str) -> str:
        t = term.lower()
        if t in text:
            return "covered"
        return "in profile, not in resume" if t in corpus else "gap"

    lines = [f"# Match report - {jd.title} @ {jd.company}\n"]
    must = [(t, _match(t, text, corpus)) for t in jd.must_have]
    nice = [(t, _match(t, text, corpus)) for t in jd.nice_to_have]
    kw = [(t, kw_status(t)) for t in dict.fromkeys(jd.keywords)]

    covered = sum(1 for _, (st, _, _) in must if st == "covered")
    partial = sum(1 for _, (st, _, _) in must if st == "partial")
    score = ((covered + 0.5 * partial) / len(must) * 100) if must else 100.0
    kw_cov = sum(1 for _, st in kw if st == "covered")

    lines.append(f"**Must-have coverage:** {covered}/{len(must)} fully, {partial} partial -> **{score:.0f}%**  ")
    lines.append(f"**ATS keywords in resume:** {kw_cov}/{len(kw)}\n")
    lines.append("_Requirements are scored on how much of their wording your resume reflects._\n")

    def table(title: str, rows: list) -> None:
        lines.append(f"## {title}\n| Item | Status | Covered | Missing |\n|---|---|---|---|")
        icon = {"covered": "OK", "partial": "PARTIAL", "in profile, not in resume": "ADD?",
                "gap": "GAP", "not in resume": "ADD?"}
        if not rows:
            lines.append("| - | - | - | - |")
        for item, data in rows:
            if isinstance(data, tuple):
                st, _, found = data
                missing = sorted(_terms(item) - set(found))
                shown = ("" if st == "covered" else
                         f"{len(found)}/{len(_terms(item))}: {', '.join(missing[:8])}")
            else:
                st, shown = data, ""
            lines.append(f"| {item} | {icon.get(st, st)} {st} | {', '.join(data[2]) if isinstance(data, tuple) else ''} | {shown} |")
        lines.append("")

    table("Must have", must)
    table("Nice to have", nice)
    lines.append("## ATS keywords\n| Keyword | Status |\n|---|---|")
    lines += [f"| {t} | {kw_status(t)} |" for t, _ in kw] or ["| - | - |"]
    lines.append("")
    if jd.remote:
        lines += remote_section(profile, resume)
    lines += soft_skill_section(profile, jd, resume)
    return "\n".join(lines), score


def remote_section(profile: Profile, resume: ResumeDoc) -> list[str]:
    """Remote employers screen for remote experience: show which of the profile's evidence made it in."""
    lines = ["## Remote work\n_The job is remote - employers look for proof you work well remotely._\n"]
    ev = remote_evidence(profile)
    if not ev:
        lines.append("Your profile shows no remote, async, freelance or open-source work. If you have done any, add "
                     "it to profile.yaml (a role's location `Remote`, or a bullet that says how you worked).\n")
        return lines
    used = {e.source_id for e in [*resume.experience, *resume.projects]}
    used |= {b.source_id for e in [*resume.experience, *resume.projects] for b in e.bullets}
    lines.append("| Evidence | In resume |\n|---|---|")
    lines += [f"| {desc.replace('|', '/')} | {'yes' if i in used else 'ADD? no'} |" for i, desc in ev]
    lines.append("")
    return lines


def soft_skill_section(profile: Profile, jd: JobPosting, resume: ResumeDoc) -> list[str]:
    """Soft skills the posting asks for, and which resume bullet shows each (shown, not claimed)."""
    asked = posting_soft_skills(jd)
    if not asked:
        return []
    used = {b.source_id: b.text for e in [*resume.experience, *resume.projects] for b in e.bullets}
    lines = ["## Soft skills\n_Shown by what a bullet says you did, not by adjectives._\n",
             "| Asked for | Shown by |\n|---|---|"]
    for skill in asked:
        ev = soft_evidence(profile, skill)
        in_resume = next((i for i, _ in ev if i in used), None)
        if skill.whole_profile:
            shown = f"OK {ev[0][1]}" if ev else "GAP not in your profile"
        elif in_resume:
            shown = f"OK \"{used[in_resume]}\""
        elif ev:
            shown = f"ADD? not in this resume; your profile has \"{ev[0][1]}\""
        else:
            shown = "GAP no bullet in your profile shows it - add one if you have an example"
        lines.append(f"| {skill.name} | {shown.replace('|', '/')} |")
    lines.append("")
    return lines


def issues_md(issues: list[ReviewIssue]) -> str:
    if not issues:
        return "# Review\n\nNo issues found."
    order = {"error": 0, "warning": 1, "info": 2}
    rows = sorted(issues, key=lambda i: order.get(i.severity, 3))
    return "# Review\n\n" + "\n".join(f"- **{i.severity.upper()}** [{i.location}] {i.message}" for i in rows)
