"""Outreach messages for an application: a LinkedIn connection note, a referral ask and a follow-up email."""
from __future__ import annotations

import re

from . import prompts
from .llm import LLM, structured
from .models import CompanyResearch, JobPosting, Outreach, Profile, ResumeDoc
from .tailoring import job_context, unsupported_terms
from .utils import numbers_in

NOTE_LIMIT = 200  # LinkedIn connection-note limit for free accounts (Premium allows 300)
_PLACEHOLDER = re.compile(r"\[[^\]]*\]")  # [Name] and similar fill-ins are not claims


def write(llm: LLM, profile: Profile, jd: JobPosting, research: CompanyResearch | None,
          resume: ResumeDoc | None = None, instructions: str = "") -> Outreach:
    user = job_context(profile, jd, research)
    if resume:
        user += f"\n\nTAILORED RESUME (what they will see):\n{resume.plain_text()}"
    if instructions:
        user += f"\n\nADDITIONAL INSTRUCTIONS FROM CANDIDATE:\n{instructions}"
    return structured(llm, prompts.OUTREACH, user, Outreach, temperature=0.5)


def check(profile: Profile, jd: JobPosting, research: CompanyResearch | None, out: Outreach) -> dict[str, list[str]]:
    """Warnings per message: the note's length, numbers and names that the profile, posting and research lack."""
    sources = f"{profile.all_text()} {jd.model_dump_json()} {research.model_dump_json() if research else ''}"
    corpus, known_numbers = sources.lower(), numbers_in(sources)
    messages = {"connection_note": out.connection_note, "referral_message": out.referral_message,
                "follow_up_email": f"{out.follow_up_subject}\n{out.follow_up_email}"}
    warnings: dict[str, list[str]] = {}
    for key, text in messages.items():
        claims = _PLACEHOLDER.sub(" ", text)
        notes: list[str] = []
        if key == "connection_note" and len(text) > NOTE_LIMIT:
            notes.append(f"{len(text)} characters - LinkedIn cuts free-account notes at {NOTE_LIMIT}; shorten it")
        if extra := sorted(numbers_in(claims) - known_numbers):
            notes.append(f"Numbers not in your profile, the posting or the research: {', '.join(extra)}")
        if names := sorted(unsupported_terms(claims, corpus)):
            notes.append(f"Names/tools not in your profile, the posting or the research: {', '.join(names)}")
        if notes:
            warnings[key] = notes
    return warnings


def outreach_md(out: Outreach, jd: JobPosting, warnings: dict[str, list[str]]) -> str:
    def warn(key: str) -> list[str]:
        return [f"\n> ⚠ {w}" for w in warnings.get(key, [])]

    lines = [f"# Outreach - {jd.title} @ {jd.company}\n",
             f"## LinkedIn connection note ({len(out.connection_note)}/{NOTE_LIMIT} characters)\n",
             out.connection_note, *warn("connection_note"),
             f"\n## Message to someone at {jd.company} (about the team, or a referral)\n",
             out.referral_message, *warn("referral_message"),
             "\n## Follow-up email, about a week after applying\n",
             f"**Subject:** {out.follow_up_subject}\n", out.follow_up_email, *warn("follow_up_email")]
    return "\n".join(lines) + "\n"
