# Resume Tailor

Research a company and generate a **truthful, tailored resume + cover letter** from your master profile.
CLI + web UI, Claude / Gemini / DeepSeek (or any OpenAI-compatible endpoint).

## Setup
```bash
uv sync
cp .env.example .env        # add ANTHROPIC_API_KEY / GEMINI_API_KEY / DEEPSEEK_*
uv run tailor providers     # check which providers are configured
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
- `profile.yaml` is the only source of facts. Every bullet has an id.
- The LLM returns **only wording + source ids**. Employers, titles, dates and education are filled in
  from your profile by code, so the model cannot change them.
- Bullets with unknown source ids are dropped.
- Numbers that don't appear in the source bullet are flagged as errors.
- Skills not found in your profile are flagged.
- An optional second LLM review pass checks for anything the rules miss.
- Put true facts that aren't on your resume into `extra_notes` in `profile.yaml`.

## Providers
| name | env | notes |
|---|---|---|
| claude | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | default |
| gemini | `GEMINI_API_KEY`, `GEMINI_MODEL` | JSON mode |
| deepseek | `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL` | any OpenAI-compatible endpoint; set `DEEPSEEK_JSON_MODE=false` if unsupported |

To add another provider, subclass `LLM` in `src/tailor/llm/providers.py` and register it in `registry.py`.

## Research
Uses the company website (`/`, `/about`, `/careers`, `/blog`, ...) plus DuckDuckGo news/search (no key).
Set `TAVILY_API_KEY` for better search results. If a job page needs JavaScript, paste the text instead.

## Tests
```bash
uv run pytest      # offline end-to-end test with a fake LLM
```
