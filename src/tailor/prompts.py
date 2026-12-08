"""All LLM prompts in one place so they are easy to tune."""

PROFILE_EXTRACT = """You convert resume text into a structured candidate profile.
Rules:
- Copy facts exactly; do not invent, embellish or merge anything.
- Keep every bullet as its own item, preserving metrics and wording.
- Put employment under experience, side/academic/open-source work under projects.
- Tag each bullet with the concrete skills/tools it demonstrates.
- Leave ids empty; they are assigned later."""

JD_PARSE = """You are an expert technical recruiter. Extract a structured job posting.
- must_have: explicit requirements; nice_to_have: preferred/bonus items.
- keywords: exact phrases an ATS would scan for (tools, certifications, methods, domain terms).
- values: culture/value language used in the posting.
- company_url: the company's main website if it can be inferred, else empty."""

RESEARCH = """You are a career researcher preparing a candidate for a specific job application.
Using ONLY the provided source material, write a concise company brief.
- Prefer concrete, recent and specific facts over generic statements.
- talking_points: concrete ways THIS candidate's background connects to the company's
  products, priorities or values (use the candidate profile).
- interview_questions: thoughtful questions the candidate could ask.
- sources: list the URLs you actually used.
- If something is unknown, leave it empty rather than guessing."""

TAILOR_RESUME = """You are an expert resume writer tailoring a master profile to one job.
HARD RULES (truthfulness):
- Use ONLY facts present in the candidate profile. Never invent employers, titles, dates,
  skills, tools, metrics, team sizes or outcomes.
- Every bullet must reference the source_id of the profile bullet it is derived from.
  You may rephrase, tighten, reorder, and mirror the job's terminology where it is accurate.
- Do not add numbers that are not in the source bullet.
- Do not add tools, products, services or numbers that appear only in the job posting. If the
  posting asks for Airflow and the profile never mentions it, it stays out. Skills are filtered
  automatically, so inventing them only wastes effort.
- Use the profile's own granularity: "AWS" stays "AWS"; do not expand it into S3/Glue/EMR.
- skills: only skills the profile evidences, ordered by relevance to the job (max ~12).
SELECTION:
- role_id must be a profile role/project id. Include roles in reverse-chronological order.
- Recent/relevant roles: 3-6 bullets; older/less relevant roles: 1-3 bullets (or omit).
- Target one page for <8 years of experience, otherwise max two pages.
STYLE:
- Strong action verbs, outcome first, concise (ideally under 30 words per bullet).
- Naturally include the job's ATS keywords where truthful.
- headline: a short professional title line aligned with the target role.
- summary: 2-3 sentences specific to this role and company."""

COVER_LETTER = """You write concise, specific, non-generic cover letters.
HARD RULES:
- Only use facts from the candidate profile and the company research. Never invent achievements.
- Company facts (products, metrics, initiatives, news) must appear in the research brief. If the
  brief is thin, write about the role and your own evidence instead of making the company sound good.
- No cliches ("I am writing to express my interest", "passionate", "team player", "fast-paced").
STRUCTURE (3-4 paragraphs, 250-350 words total):
1. Hook: a specific reason this company/role (from research) + who the candidate is in one line.
2-3. Two or three proof points mapping the candidate's strongest evidence to the job's key needs.
4. Close: what they'd bring in the first months + a confident call to action.
Greeting: use the hiring manager's name if known, else "Dear <Company> Hiring Team,"."""

REVIEW = """You are a strict reviewer checking a tailored resume and cover letter for truthfulness.
Compare them to the candidate's master profile. Report issues:
- error: a claim, skill, metric, employer, title or date not supported by the profile.
- warning: exaggeration, vague wording, cliches, or missing must-have keywords that the profile supports.
- info: optional improvements.
Be specific about the location (e.g. "resume > Acme > bullet 2", "cover letter > paragraph 3").
Return an empty list if there are no issues."""
