"""Soft skills: which ones a posting asks for, and which profile bullets show them.

Deterministic word lists, like the remote-work evidence. A skill counts as shown only by a bullet that describes
doing it ("presented", "mentored", "debugged"), never by an adjective ("great communicator"). Used to steer bullet
selection, in the match report and in the skill-gap report.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .models import JobPosting, Profile


@dataclass(frozen=True)
class SoftSkill:
    name: str
    asks: re.Pattern[str]  # posting wording that asks for it
    shows: re.Pattern[str]  # wording that shows it
    whole_profile: bool = False  # shown anywhere in the profile (a language), not by a bullet
    role_shows: re.Pattern[str] | None = None  # a role title/employer that shows it for the role's bullets


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


SOFT_SKILLS = [
    SoftSkill("communication",
              _rx(r"\bcommunicat\w*|\b(?:written|verbal) (?:and|&) (?:written|verbal)\b|\barticulate\b"),
              _rx(r"\b(?:present(?:ed|ing|s)?|demo(?:ed|s)?|document(?:ed|ing|ation)?|wrote|written|report(?:ed|ing)|"
                  r"explain\w*|stakeholders?)\b")),
    SoftSkill("collaboration",
              _rx(r"\bcollaborat\w*|\bteam ?work\w*|\bteam player\b|\bcross[- ]functional\b|\bwork(?:ing)? closely\b"),
              _rx(r"\b(?:collaborat\w*|partner(?:ed|ing|s)? with|cross[- ]functional|pair(?:ed|ing)|together with|"
                  r"with (?:the )?(?:\w+ ){0,2}teams?)\b")),
    SoftSkill("ownership",
              _rx(r"\bownership\b|\baccountab\w*|\btake (?:full )?ownership\b|\bend[- ]to[- ]end\b"),
              _rx(r"\b(?:owned|led|drove|initiated|spearhead\w*|end[- ]to[- ]end|from scratch|single[- ]handedly|"
                  r"founded)\b")),
    SoftSkill("self-management",
              _rx(r"\bself[- ](?:motivated|starter|directed|managed|driven|organi[sz]ed)\b|\bautonom\w*|"
                  r"\bindependently\b|\bproactive\w*"),
              _rx(r"\b(?:independent(?:ly)?|freelanc\w*|self[- ]directed|sole (?:developer|engineer)|on my own)\b"),
              role_shows=_rx(r"\b(?:freelanc\w*|self[- ]employed|contractor|founder|co-founder)\b")),
    SoftSkill("problem solving",
              _rx(r"\bproblem[- ]solv\w*|\banalytical\b|\btroubleshoot\w*|\bcritical thinking\b"),
              _rx(r"\b(?:solv\w*|fix(?:ed|es|ing)?|debug\w*|resolv\w*|troubleshoot\w*|diagnos\w*|root cause|"
                  r"optimi[sz]\w*)\b")),
    SoftSkill("mentoring & leadership",
              _rx(r"\bmentor\w*|\bleadership\b|\blead (?:a|the) team\b|\bcoach\w*"),
              _rx(r"\b(?:mentor\w*|coach\w*|onboard(?:ed|ing)|led (?:a |the )?(?:\w+ )?team|trained|taught|"
                  r"supervis\w*)\b")),
    SoftSkill("time management",
              _rx(r"\btime management\b|\bprioriti[sz]\w*|\bdeadlines?\b|\bmulti-?task\w*"),
              _rx(r"\b(?:deadlines?|on time|ahead of schedule|prioriti[sz]\w*|sprints?|release cycles?)\b")),
    SoftSkill("attention to detail",
              _rx(r"\battention to detail\b|\bdetail[- ]oriented\b|\bmeticulous\b"),
              _rx(r"\b(?:tests?|tested|testing|code reviews?|reviewed|quality|accessib\w*|pixel[- ]perfect)\b")),
    SoftSkill("adaptability",
              _rx(r"\bfast[- ]paced\b|\badaptab\w*|\b(?:quick|fast) learner\b|\beager to learn\b|\bgrowth mindset\b|"
                  r"\bwilling(?:ness)? to learn\b"),
              _rx(r"\b(?:migrat\w*|adopt(?:ed|ing)|learn(?:ed|t|ing)|transition\w*|picked up|switched to)\b")),
    SoftSkill("English", _rx(r"\benglish\b"), _rx(r"\benglish\b"), whole_profile=True),
]


def asked_in(text: str) -> list[SoftSkill]:
    return [s for s in SOFT_SKILLS if s.asks.search(text)]


def posting_soft_skills(jd: JobPosting) -> list[SoftSkill]:
    """Soft skills the parsed posting asks for (requirements, responsibilities, values, summary)."""
    return asked_in("\n".join([jd.summary, *jd.must_have, *jd.nice_to_have, *jd.responsibilities, *jd.values]))


def evidence(profile: Profile, skill: SoftSkill) -> list[tuple[str, str]]:
    """(id, text) of what shows the skill: bullets, or ('profile', ...) for a language named anywhere."""
    if skill.whole_profile:
        return [("profile", f"{skill.name} is mentioned in your profile")] if skill.shows.search(
            profile.all_text()) else []
    return [(b.id, b.text) for r in profile.roles() for b in r.bullets
            if skill.shows.search(b.text) or (skill.role_shows and skill.role_shows.search(f"{r.title} {r.organization}"))]
