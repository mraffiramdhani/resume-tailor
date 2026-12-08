# Resume Tailor

Research a company and generate a **truthful, tailored resume + cover letter** from your master profile.
CLI + web UI. Claude and Gemini use the logins you already have - no API keys needed.

## Setup
```bash
uv sync
cp .env.example .env
uv run tailor providers            # shows which auth each provider will use
uv run tailor login claude         # reuses your Claude Code login (`claude` CLI)
uv run tailor login gemini         # opens a browser: sign in with your Google account
```

## Usage
```bash
uv run tailor init my_resume.pdf                 # PDF -> profile.yaml (review & edit it!)
uv run tailor apply https://boards.greenhouse.io/acme/jobs/123
uv run tailor apply -f jd.txt -w https://acme.com -n "emphasise leadership" -p deepseek
uv run tailor apply <url> --review-provider gemini   # second model checks for fabrication
uv run tailor list
uv run tailor regen acme resume -n "shorter, one page"
uv run tailor export acme                        # after editing resume.json / cover_letter.json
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
`cover_letter.{json,docx,pdf}`, `jd.json`, `sources.json`.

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
| **gemini** | your Google account (`GEMINI_AUTH=oauth`) | `tailor login gemini` runs an OAuth loopback flow (PKCE) with Gemini CLI's public client and stores the token in `~/.resume-tailor/gemini_oauth.json`; existing Gemini CLI credentials (`~/.gemini/oauth_creds.json`) are reused automatically. Requests go to Cloud Code Assist, so a free Google account is enough |
| **deepseek** | API key | `DEEPSEEK_*` env vars; any OpenAI-compatible endpoint |

Other modes: `CLAUDE_AUTH=cli` drives the installed `claude` CLI in headless mode (closest to
Anthropic's intended usage), `CLAUDE_AUTH=api` / `GEMINI_AUTH=api` use API keys. The default
`oauth` mode falls back to those automatically if credentials are missing.

> Claude subscription tokens are issued for Claude Code itself; using them from another client is a
> grey area in Anthropic's terms. Use `CLAUDE_AUTH=cli` (or an API key) if you want to stay clearly within them.

To add another provider, subclass `LLM` in `src/tailor/llm/providers.py` and register a factory in `registry.py`.

## Research
Uses the company website (`/`, `/about`, `/careers`, `/blog`, ...) plus DuckDuckGo news/search (no key).
Set `TAVILY_API_KEY` for better search results. If a job page needs JavaScript, paste the text instead.

## Tests
```bash
uv run pytest      # offline end-to-end test with a fake LLM
```
