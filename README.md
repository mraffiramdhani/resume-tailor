# Resume Tailor

Research a company and generate a **truthful, tailored resume + cover letter** from your master profile.
Can also crawl job boards for postings that match your profile.
CLI + web UI. Claude and Gemini use the logins you already have - no API keys needed.

## Setup
```bash
uv sync
cp .env.example .env
uv run tailor providers            # shows which auth each provider will use
uv run tailor login claude         # reuses your Claude Code login (`claude` CLI)
uv run tailor login gemini         # signs the Antigravity CLI (`agy`) in with your Google account
```

## Usage
```bash
uv run tailor init my_resume.pdf                 # PDF -> profile.yaml (review & edit it!)
uv run tailor apply https://boards.greenhouse.io/acme/jobs/123
uv run tailor apply -f jd.txt -w https://acme.com -n "emphasise leadership" -p deepseek
uv run tailor apply <url> --review-provider gemini   # second model checks for fabrication
uv run tailor find                               # crawl job boards for postings matching your profile
uv run tailor find -t "Frontend Engineer" -l Singapore --check 10   # + LLM fit check of the top 10
uv run tailor jobs                               # saved postings, best match first
uv run tailor apply --job 12                     # tailor for saved posting 12
uv run tailor ignore 7 9                         # hide postings (also in future searches)
uv run tailor gaps                               # skills your saved matches ask for that your profile lacks
uv run tailor list
uv run tailor regen acme resume -n "shorter, one page"
uv run tailor export acme                        # after editing resume.json / cover_letter.json
uv run tailor prep acme -n "technical round"     # interview prep for an application
uv run tailor reach acme                         # LinkedIn note, referral ask and follow-up email
uv run tailor status acme applied
uv run tailor ui                                 # web UI at http://localhost:8501
```

## Pipeline
```
JD (URL/text) -> parse -> company research (site pages + news + search) -> tailor resume
  -> cover letter -> review (rule checks + LLM) -> match report -> DOCX + PDF
```

Each application gets a folder in `applications/<date>-<company>-<role>/`:
`research_brief.md`, `match_report.md`, `review.md`, `resume.{json,docx,pdf}`,
`cover_letter.{json,docx,pdf}`, `jd.json`, `sources.json`, and `interview_prep.{md,json}` / `outreach.{md,json}` once
you run `tailor prep` / `tailor reach`.

**Remote roles.** A posting is treated as remote when it says so (or its location is "Remote"/"Anywhere", not
hybrid). Remote employers look for proof you work well remotely, so the resume then prefers your remote evidence:
roles whose location, employer or title says remote/freelance, and bullets about remote, async, distributed,
time-zone, freelance or open-source work. The cover letter gives one proof point from it, and the match report gets
a **Remote work** section showing which evidence made it into the resume. With no evidence in the profile, nothing
remote is claimed and the report tells you to add it if you have some.

**Soft skills.** Communication, collaboration, ownership, self-management, problem solving, mentoring, time
management, attention to detail, adaptability and English are recognised in the posting by their usual wording.
A soft skill counts as shown only when a bullet says what you did ("presented to stakeholders", "debugged",
"mentored"; a freelance or founder role counts as self-management) - never by adjectives like "great communicator".
The resume keeps a bullet that shows each one the posting asks for, the cover letter shows one or two through an
example, and the match report's **Soft skills** section lists the bullet that shows each, or "GAP" when no bullet in
your profile does.

**Profile check.** `tailor init`, `tailor apply` and the Profile tab warn when the profile has no email, LinkedIn,
GitHub/GitLab or portfolio link - hiring managers look candidates up before inviting them.

## Interview prep
`tailor prep <app>` (or the **Interview prep** tab of an application) writes `interview_prep.md`:
- a 60-second "tell me about yourself" pitch for the role;
- 8-12 questions the employer is likely to ask, from the posting's must-haves, responsibilities and values, each with
  STAR notes (situation, task, action, result) built from the profile bullets it cites - quoted underneath so you can
  check them. Must-haves you lack come as **gap** questions with an honest way to answer instead of a made-up story;
  remote roles add questions about remote work;
- the questions to ask them from the research brief, and a checklist for the video call.

Same guardrails as the resume: unknown bullet ids are dropped, and numbers that aren't in the cited bullets (or the
profile/research, when nothing is cited) are flagged under the answer.

## Outreach
`tailor reach <app>` (or the **Outreach** tab, with copy buttons) writes `outreach.md`:
- a LinkedIn connection note, checked against the 200-character limit of free accounts (Premium allows 300);
- a short message to someone at the company asking about the team or a referral - many roles are filled before
  they are advertised;
- a follow-up email to the hiring manager, to send about a week after you apply.

They use the hiring manager's name when the posting gives one, otherwise a `[Name]` placeholder. Numbers and names
that are not in your profile, the posting or the research are flagged under the message.

## Finding jobs
`tailor find` (or the **Find jobs** tab) searches for your target titles - by default your profile headline and
most recent role titles - in your profile's country, plus remote roles open to it:

| source | what | coverage |
|---|---|---|
| `linkedin` | LinkedIn's public (logged-out) job search | everywhere; LinkedIn's terms forbid automated access, so drop it via `JOB_SOURCES` if that matters to you |
| `jobstreet` | JobStreet search pages | Indonesia, Malaysia, Singapore, Philippines |
| `glints` | Glints search pages | Indonesia, Singapore, Vietnam, Malaysia, Taiwan |
| `kalibrr` | Kalibrr's job board API | Indonesia, Philippines |
| `ats` | Greenhouse / Lever / SmartRecruiters career pages via the web search backend | everywhere |
| `remotive`, `remoteok`, `workingnomads` | public remote-job APIs | remote roles whose location allows your country, "worldwide" or a `JOB_REGIONS` entry |
| `weworkremotely` | We Work Remotely RSS: latest postings + front-end, back-end and full-stack categories | remote roles whose region allows you ("Anywhere in the World", your country, `JOB_REGIONS`) |
| `realworkfromanywhere` | Real Work From Anywhere RSS | remote roles open worldwide only |
| `hackernews` | the latest "Ask HN: Who is hiring?" thread via HN's official API | posts marked remote with no region limit or one that allows you (`REMOTE (US)` and hybrid are skipped), and posts naming your country |
| `himalayas` | [Himalayas](https://himalayas.app) remote-jobs search API, per target title | postings open to your country or worldwide; set `HIMALAYAS_API_KEY` (free) for a higher rate limit |
| `companies` | public job boards (Greenhouse, Lever, Ashby APIs) of 56 remote-first employers from the list's "Companies with remote DNA" - GitLab, Canonical, 1Password, Zapier, Mozilla... | relevant titles that are remote and open to you, or in your country; add employers with `JOB_COMPANIES` |

The remote boards come from [awesome-remote-job](https://github.com/lukasz-madon/awesome-remote-job#job-boards);
only boards with a public API or feed are crawled.

Each posting is downloaded and scored 0-100 against your profile: 40% title similarity, 60% how many of your
profile's skills it mentions. `--check N` additionally asks your LLM to rate the top N for fit and flag
dealbreakers (required years, language, relocation...). Matches are saved in `tracker.db`; postings you ignore or
tailor are skipped in later searches. Boards change their pages - a source that fails is reported and skipped.

`tailor gaps` (or **Show skill gaps** under the saved matches) reads every saved posting you haven't ignored and
lists the tools and skills that many companies ask for but your profile doesn't list - "not in profile", or "in
profile, not a listed skill" when only a bullet mentions it - with an example line from a posting. Fields of study
are listed separately, and your own skills are ranked by how many companies ask for them. Soft skills the postings
ask for are listed with the profile bullet that shows each, or "nothing yet". Counts are per company,
so one employer's many postings don't dominate. If you have used a listed tool, add it to `profile.yaml`; if not,
it is a candidate to learn.

## Truthfulness guardrails
Deterministic (code, not the model):
- `profile.yaml` is the only source of facts. Every bullet has an id.
- The LLM returns **only wording + source ids**. Employers, titles, dates and education are filled in
  from your profile by code, so the model cannot change them.
- Bullets with unknown source ids are dropped.
- **Skills are filtered**: a skill survives only if the profile evidences it (`Apache Spark` passes if
  `spark` is in the profile; `Airflow` is dropped if it only appears in the job posting).
- Numbers that don't appear in the source bullet are errors.
- Capitalised names/tools (S3, Glue, Airflow) that appear in profile/research nowhere are errors.
- Company research claims whose numbers appear in no fetched source are dropped and listed as
  "unverified" - this stops a look-alike website from seeding invented company facts.
- An optional second LLM review pass catches everything else; set `--review-provider gemini` for a
  second opinion from a different model.
- Put true facts that aren't on your resume into `extra_notes` in `profile.yaml`.

## Auth / providers
No API keys are required for Claude or Gemini:

| provider | default auth | how it works |
|---|---|---|
| **claude** | your Claude Code login (`CLAUDE_AUTH=oauth`) | reads `~/.claude/.credentials.json`, refreshes the token with Claude Code's public OAuth client, calls the Messages API. The system prompt is sent as `[Claude Code identity][your prompt]`, which is what OAuth tokens require |
| **gemini** | your Google account via the Antigravity CLI (`GEMINI_AUTH=agy`) | runs `agy acp`, the [Agent Client Protocol](https://agentclientprotocol.com) server editors use, so sign-in, quota and models come from your own `agy` login. `tailor login gemini` runs `agy acp --login`. Each request is a fresh session in an empty scratch folder; the instructions go into the agent's system prompt, and tool permission requests are denied. Pick a model with `AGY_MODEL` (see `agy models`) and effort with `AGY_THINKING`. Each request also appears in your `agy` conversation history (`agy conversations clean` tidies it) |
| **deepseek** | API key | `DEEPSEEK_*` env vars; any OpenAI-compatible endpoint |

Other modes: `CLAUDE_AUTH=cli` drives the installed `claude` CLI in headless mode (closest to
Anthropic's intended usage), `CLAUDE_AUTH=api` / `GEMINI_AUTH=api` use API keys. The default modes fall back to an
API key automatically if the login (or `agy`) is missing.

> Claude subscription tokens are issued for Claude Code itself; using them from another client is a
> grey area in Anthropic's terms. Use `CLAUDE_AUTH=cli` (or an API key) if you want to stay clearly within them.

To add another provider, subclass `LLM` in `src/tailor/llm/providers.py` and register a factory in `registry.py`.

## Research
Uses the company website (`/`, `/about`, `/careers`, `/blog`, ...) plus DuckDuckGo news/search (no key).
Set `TAVILY_API_KEY` for better search results (also used by `tailor find`'s `ats` source).
If a job page needs JavaScript, paste the text instead.

## Tests
```bash
uv run pytest      # offline end-to-end test with a fake LLM
```
