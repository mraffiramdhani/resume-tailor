"""End-to-end orchestration used by both the CLI and the web UI."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from . import store
from .export import export_all
from .llm import LLM
from .models import CompanyResearch, CoverLetter, JobPosting, Profile, ResumeDoc, TailorOutput
from .profile import load_profile
from .research import dump_sources, parse_job, research_brief_md, research_company
from .tailoring import (
    issues_md, llm_review, match_report, rule_checks, tailor_resume, write_cover_letter,
)

Log = Callable[[str], None]


UNKNOWN_COMPANIES = {"", "unknown", "n/a", "none", "company", "the company"}


def run(llm: LLM, *, jd_url: str = "", jd_text: str = "", website: str = "", company: str = "",
        skip_research: bool = False,
        deep_review: bool = True, instructions: str = "", profile: Profile | None = None,
        review_llm: LLM | None = None, log: Log = print) -> Path:
    profile = profile or load_profile()

    log(f"[1/6] Parsing job posting with {llm}...")
    jd, raw = parse_job(llm, url=jd_url, text=jd_text)
    if company:
        jd.company = company
    elif jd.company.strip().lower() in UNKNOWN_COMPANIES:
        jd.company = "unknown"
        if not skip_research:
            skip_research = True
            log("      ! no company name in the posting - web research skipped (use --company / the Company field)")
    folder = store.new_folder(jd.company, jd.title)
    store.save(folder, "jd_raw.txt", raw)
    store.save(folder, "jd.json", jd)
    store.save(folder, "meta.json", {"url": jd_url, "website": website, "provider": str(llm),
                                     "instructions": instructions})
    store.upsert(folder.name, company=jd.company, title=jd.title, url=jd_url, provider=str(llm))
    log(f"      -> {jd.title} @ {jd.company}  ({folder.name})")

    research = None
    if not skip_research:
        log("[2/6] Researching company...")
        research, sources = research_company(llm, jd, profile, website=website, log=lambda m: log("      " + m))
        store.save(folder, "research.json", research)
        store.save(folder, "sources.json", dump_sources(sources))
        store.save(folder, "research_brief.md", research_brief_md(research, jd))
    else:
        log("[2/6] Research skipped.")

    log("[3/6] Tailoring resume...")
    resume, out = tailor_resume(llm, profile, jd, research, instructions)
    store.save(folder, "tailor_output.json", out)
    store.save(folder, "resume.json", resume)

    log("[4/6] Writing cover letter...")
    letter = write_cover_letter(llm, profile, jd, research, resume, instructions)
    store.save(folder, "cover_letter.json", letter)

    log("[5/6] Reviewing for truthfulness + keyword coverage...")
    review(folder, (review_llm or llm) if deep_review else None, profile=profile, out=out)

    log("[6/6] Exporting DOCX + PDF...")
    export(folder)
    log(f"Done -> {folder}")
    return folder


def review(folder: Path, llm: LLM | None, *, profile: Profile | None = None, out: TailorOutput | None = None
           ) -> float:
    profile = profile or load_profile()
    jd = store.load(folder, "jd.json", JobPosting)
    resume = store.load(folder, "resume.json", ResumeDoc)
    letter = store.load(folder, "cover_letter.json", CoverLetter)
    out = out or store.load(folder, "tailor_output.json", TailorOutput)
    research = store.load(folder, "research.json", CompanyResearch)
    issues = rule_checks(profile, out, resume, letter, research)
    if llm:
        try:
            issues += llm_review(llm, profile, jd, resume, letter)
        except Exception as e:  # review is best-effort
            from .models import ReviewIssue
            issues.append(ReviewIssue(severity="info", location="review", message=f"LLM review failed: {e}"))
    store.save(folder, "review.md", issues_md(issues))
    store.save(folder, "review.json", [i.model_dump() for i in issues])
    report, score = match_report(profile, jd, resume)
    store.save(folder, "match_report.md", report)
    store.upsert(folder.name, score=round(score, 1))
    return score


def regenerate(folder: Path, llm: LLM, what: str, instructions: str = "", log: Log = print) -> None:
    """what: research | resume | letter"""
    profile = load_profile()
    jd = store.load(folder, "jd.json", JobPosting)
    research = store.load(folder, "research.json", CompanyResearch)
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8")) if (folder / "meta.json").exists() else {}
    if what == "research":
        research, sources = research_company(llm, jd, profile, website=meta.get("website", ""), log=log)
        store.save(folder, "research.json", research)
        store.save(folder, "sources.json", dump_sources(sources))
        store.save(folder, "research_brief.md", research_brief_md(research, jd))
    elif what == "resume":
        resume, out = tailor_resume(llm, profile, jd, research, instructions)
        store.save(folder, "tailor_output.json", out)
        store.save(folder, "resume.json", resume)
    elif what == "letter":
        resume = store.load(folder, "resume.json", ResumeDoc)
        store.save(folder, "cover_letter.json", write_cover_letter(llm, profile, jd, research, resume, instructions))
    else:
        raise ValueError("what must be research | resume | letter")
    review(folder, None, profile=profile)
    export(folder)


def export(folder: Path) -> list[Path]:
    jd = store.load(folder, "jd.json", JobPosting)
    resume = store.load(folder, "resume.json", ResumeDoc)
    letter = store.load(folder, "cover_letter.json", CoverLetter)
    return export_all(folder, resume, letter, jd.company if jd else "")
