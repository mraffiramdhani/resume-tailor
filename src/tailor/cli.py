from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.table import Table

from . import pipeline, store
from .config import profile_path
from .jobs import SOURCES, find_jobs
from .llm import get_provider, provider_status

app = typer.Typer(help="Research a company and tailor your resume + cover letter.", no_args_is_help=True)
con = Console()

ProviderOpt = typer.Option(None, "--provider", "-p", help="claude | gemini | deepseek (default: DEFAULT_PROVIDER)")
ModelOpt = typer.Option(None, "--model", "-m", help="Override the provider's model")
SourceOpt = typer.Option(None, "--source", "-s", help=f"Job source (repeatable): {' | '.join(SOURCES)}")
TopOpt = typer.Option(25, "--top", help="How many postings to list (0 = all)")


@app.command()
def providers():
    """Show which auth each provider will use."""
    t = Table("provider", "auth", "ready")
    for name, (mode, ok) in provider_status().items():
        t.add_row(name, mode, "[green]yes[/]" if ok else "[red]no[/]")
    con.print(t)
    con.print("[dim]claude: your `claude` login (CLAUDE_AUTH=oauth|cli|api)"
              "  gemini: your Google account through the Antigravity CLI (GEMINI_AUTH=agy|api)[/]")


@app.command()
def login(provider: str = typer.Argument("gemini", help="gemini | claude")):
    """Sign in to the Antigravity CLI with your Google account (Gemini), or check your Claude Code login."""
    if provider.lower().startswith("g"):
        from .llm.agy import agy_path

        exe = agy_path()
        if not exe:
            con.print("Install the Antigravity CLI first: https://antigravity.google/docs/install?tab=cli")
            raise typer.Exit(1)
        # agy's own terminal sign-in: open the printed link, sign in with Google, paste the code back
        if subprocess.run([exe, "acp", "--login"], check=False).returncode != 0:
            raise typer.Exit(1)
        con.print("[green]Signed in to the Antigravity CLI with your Google account[/]")
    elif provider.lower().startswith("c"):
        from .llm.claude_code import ClaudeCodeLLM, cli_available, credentials_path, load_creds

        creds = load_creds()
        if creds is None:
            con.print(f"[yellow]No credentials at {credentials_path()}[/]")
            if not cli_available():
                con.print("Install Claude Code and run [bold]claude[/] to log in.")
                raise typer.Exit(1)
            con.print("Run [bold]claude[/] and use /login - the CLI writes the credentials this tool reuses.")
            raise typer.Exit(1)
        with con.status("Checking your Claude Code token..."):
            ClaudeCodeLLM().complete("", "Reply with OK.", max_tokens=8, temperature=0)
        con.print(f"[green]Claude Code login works[/] ({credentials_path()})")
    else:
        con.print("[red]Use `tailor login gemini` or `tailor login claude`[/]")
        raise typer.Exit(1)


@app.command()
def init(resume: Path = typer.Argument(..., exists=True, help="Your resume PDF (or .md/.txt)"),
         provider: str | None = ProviderOpt, model: str | None = ModelOpt,
         force: bool = typer.Option(False, "--force", help="Overwrite existing profile.yaml")):
    """Import your resume into profile.yaml (your editable master profile)."""
    from .profile import import_resume, profile_warnings, save_profile

    if profile_path().exists() and not force:
        con.print(f"[yellow]{profile_path()} exists. Use --force to overwrite.[/]")
        raise typer.Exit(1)
    llm = get_provider(provider, model)
    with con.status(f"Extracting profile with {llm}..."):
        prof = import_resume(llm, resume)
    path = save_profile(prof)
    n = sum(len(r.bullets) for r in prof.roles())
    con.print(f"[green]Saved {path}[/] - {len(prof.experience)} roles, {len(prof.projects)} projects, {n} bullets.")
    con.print("Review it, fix anything wrong, and add extra facts to [bold]extra_notes[/].")
    for w in profile_warnings(prof):
        con.print(f"[yellow]! {w}[/]")


@app.command()
def apply(job: str = typer.Argument("", help="Job posting URL (or omit and use --jd-file / --job)"),
          jd_file: Path | None = typer.Option(None, "--jd-file", "-f", exists=True, help="Job description text file"),
          job_id: int | None = typer.Option(None, "--job", "-j", help="A posting saved by `tailor find` (its id)"),
          website: str = typer.Option("", "--website", "-w", help="Company website (auto-detected if omitted)"),
          company: str = typer.Option("", "--company", "-c", help="Company name if the posting omits it"),
          instructions: str = typer.Option("", "--note", "-n", help="Extra instructions, e.g. 'emphasise leadership'"),
          no_research: bool = typer.Option(False, "--no-research", help="Skip web research"),
          no_review: bool = typer.Option(False, "--no-review", help="Skip LLM review pass (rule checks still run)"),
          review_provider: str | None = typer.Option(None, "--review-provider", help="Use a different LLM to review"),
          provider: str | None = ProviderOpt, model: str | None = ModelOpt):
    """Research the company and generate a tailored resume + cover letter."""
    text = jd_file.read_text(encoding="utf-8") if jd_file else ""
    if job_id is None and not job and not text:
        con.print("[red]Give a job URL, --jd-file or --job[/]")
        raise typer.Exit(1)
    llm = get_provider(provider, model)
    rev = get_provider(review_provider) if review_provider else None
    opts = {"website": website, "company": company, "skip_research": no_research, "deep_review": not no_review,
            "instructions": instructions, "review_llm": rev, "log": con.print}
    if job_id is not None:
        folder = pipeline.run_job(llm, job_id, **opts)
    else:
        folder = pipeline.run(llm, jd_url=job, jd_text=text, **opts)
    con.print(Markdown((folder / "review.md").read_text(encoding="utf-8")))
    con.print(f"\n[bold green]Files in {folder}[/]")


def _print_jobs(rows: list[dict], top: int) -> None:
    if not rows:
        con.print("[dim]No saved job postings - run `tailor find`.[/]")
        return
    t = Table("id", "match", "fit", "role", "location", "source", box=None, header_style="bold")
    t.columns[3].overflow = "fold"  # keep URLs whole so they stay clickable / copyable
    shown = rows[:top] if top > 0 else rows
    for r in shown:
        role = f"[bold]{escape(r['title'] or '?')}[/] @ {escape(r['company'] or '?')}\n[dim]{escape(r['url'])}[/]"
        if r["fit_reason"]:
            role += f"\n[italic]{escape(r['fit_reason'])}[/]"
        source = r["source"] if r["status"] == "new" else f"{r['source']} ({r['status']})"
        t.add_row(str(r["id"]), f"{r['score']:.0f}", "-" if r["fit"] is None else f"{r['fit']:.0f}", role,
                  escape(r["location"] or ""), source)
    con.print(t)
    if len(shown) < len(rows):
        con.print(f"[dim]Showing {len(shown)} of {len(rows)} - `tailor jobs --top 0` lists all.[/]")
    con.print("[dim]Tailor one: `tailor apply --job <id>`   hide one: `tailor ignore <id>`[/]")


@app.command()
def find(title: list[str] | None = typer.Option(None, "--title", "-t",
                                                help="Job title to search (repeatable; default: from your profile)"),
         location: str | None = typer.Option(None, "--location", "-l",
                                             help="Country to search (default: from your profile; '' = anywhere)"),
         no_remote: bool = typer.Option(False, "--no-remote", help="Skip remote roles"),
         source: list[str] | None = SourceOpt,
         limit: int = typer.Option(60, "--limit", help="Max postings to download"),
         min_score: int = typer.Option(30, "--min-score", help="Hide postings that match less (0-100)"),
         check: int = typer.Option(0, "--check", help="LLM fit check of the top N matches (0 = off)"),
         top: int = TopOpt, provider: str | None = ProviderOpt, model: str | None = ModelOpt):
    """Crawl job boards for postings that match your profile and save them."""
    from .profile import load_profile

    llm = get_provider(provider, model) if check > 0 else None
    try:
        find_jobs(load_profile(), titles=title, location=location, remote=not no_remote, sources=source,
                  limit=limit, min_score=min_score, llm=llm, check=check, log=con.print)
    except ValueError as e:
        con.print(f"[red]{e}[/]")
        raise typer.Exit(1) from e
    _print_jobs(store.list_jobs(), top)


@app.command()
def jobs(show_all: bool = typer.Option(False, "--all", help="Include ignored and tailored postings"),
         top: int = TopOpt):
    """List job postings saved by `tailor find`, best match first."""
    _print_jobs(store.list_jobs(include_all=show_all), top)


@app.command()
def ignore(job_ids: list[int] = typer.Argument(..., help="Posting id(s) from `tailor jobs`")):
    """Hide saved job postings (they also stay hidden in future searches)."""
    try:
        for job_id in job_ids:
            store.update_job(job_id, status="ignored")
    except KeyError as e:
        con.print(f"[red]{e.args[0]}[/]")
        raise typer.Exit(1) from e
    con.print(f"[green]Ignored {len(job_ids)} posting(s)[/]")


GAP_STATUS = {"missing": "[red]not in profile[/]", "unlisted": "[yellow]in profile, not a listed skill[/]",
              "yours": "[green]your field[/]", "other": "[dim]other field[/]"}


@app.command()
def gaps(top: int = typer.Option(25, "--top", help="How many terms to list"),
         min_share: int = typer.Option(10, "--min-share", help="Only terms used by at least this percent of companies")):
    """Skills and tools your saved job matches ask for that your profile doesn't show."""
    from .gaps import saved_postings, skill_gaps
    from .profile import load_profile

    postings = saved_postings()
    if not postings:
        con.print("[dim]No saved job postings - run `tailor find` first.[/]")
        return
    rep = skill_gaps(load_profile(), postings, min_share=min_share / 100, top=top)
    con.print(f"[bold]{rep.postings} saved postings from {rep.companies} companies[/]\n")

    def share(n: int) -> str:
        return f"{n} ({100 * n / rep.companies:.0f}%)"

    for title, terms in (("Asked for, but not among your skills", rep.gaps), ("Fields of study asked for", rep.degrees)):
        if not terms:
            continue
        t = Table("term", "companies", "your profile", "example", title=title, title_justify="left", box=None,
                  header_style="bold")
        t.columns[3].overflow = "fold"
        for g in terms:
            t.add_row(escape(g.term), share(g.companies), GAP_STATUS[g.status], f"[dim]{escape(g.example)}[/]")
        con.print(t, "")
    if not rep.gaps:
        con.print(f"[green]No skill used by {min_share}%+ of the companies is missing from your profile.[/]\n")
    t = Table("your skill", "companies asking", title="Your skills by demand", title_justify="left", box=None,
              header_style="bold")
    for skill, n in rep.strengths:
        t.add_row(escape(skill), share(n))
    con.print(t)
    if rep.soft:
        t = Table("soft skill", "companies", "shown in your profile by", title="Soft skills companies ask for",
                  title_justify="left", box=None, header_style="bold")
        t.columns[2].overflow = "fold"
        for s in rep.soft:
            t.add_row(escape(s.skill), share(s.companies),
                      f"[green]{escape(s.shown_by)}[/]" if s.shown_by else "[red]nothing yet[/]")
        con.print("", t)
    con.print("\n[dim]Used one of these? Add it to profile.yaml (skills, or a bullet that shows it) - your resumes and "
              "match scores pick it up. Never used it? It is a candidate to learn. A soft skill counts when a bullet "
              "says what you did (presented, mentored, debugged...), not when it is claimed.[/]")


@app.command()
def regen(app_id: str = typer.Argument(..., help="Application folder (or unique part of its name)"),
          what: str = typer.Argument(..., help="research | resume | letter"),
          instructions: str = typer.Option("", "--note", "-n"),
          provider: str | None = ProviderOpt, model: str | None = ModelOpt):
    """Regenerate one part of an application (with optional new instructions)."""
    folder = store.resolve(app_id)
    pipeline.regenerate(folder, get_provider(provider, model), what, instructions, log=con.print)
    con.print(f"[green]Regenerated {what} in {folder}[/]")


@app.command()
def prep(app_id: str = typer.Argument(..., help="Application folder (or unique part of its name)"),
         instructions: str = typer.Option("", "--note", "-n", help="Extra instructions, e.g. 'system design round'"),
         provider: str | None = ProviderOpt, model: str | None = ModelOpt):
    """Interview prep: likely questions with STAR answers from your profile, a pitch and a call checklist."""
    folder = store.resolve(app_id)
    path = pipeline.interview_prep(folder, get_provider(provider, model), instructions, log=con.print)
    con.print(Markdown(path.read_text(encoding="utf-8")))
    con.print(f"\n[bold green]Saved {path}[/]")


@app.command()
def reach(app_id: str = typer.Argument(..., help="Application folder (or unique part of its name)"),
          instructions: str = typer.Option("", "--note", "-n", help="Extra instructions, e.g. 'we met at JSConf'"),
          provider: str | None = ProviderOpt, model: str | None = ModelOpt):
    """Outreach for an application: LinkedIn connection note, referral ask and follow-up email."""
    folder = store.resolve(app_id)
    path = pipeline.reach_out(folder, get_provider(provider, model), instructions, log=con.print)
    con.print(Markdown(path.read_text(encoding="utf-8")))
    con.print(f"\n[bold green]Saved {path}[/]")


@app.command()
def export(app_id: str = typer.Argument(..., help="Application folder (or unique part of its name)")):
    """Re-export DOCX/PDF after hand-editing resume.json / cover_letter.json."""
    folder = store.resolve(app_id)
    pipeline.review(folder, None)
    for p in pipeline.export(folder):
        con.print(f"[green]{p}[/]")


@app.command("list")
def list_cmd():
    """List tracked applications."""
    apps = store.list_apps()
    if not apps:
        con.print("[dim]No applications yet - run `tailor apply <url>`.[/]")
        return
    def cells(a):
        short = a["id"][11:] if len(a["id"]) > 11 else a["id"]   # drop the date prefix
        short = short if len(short) <= 24 else short[:23] + "."
        score = f"{a['score']:.0f}%" if a["score"] is not None else "-"
        suffix = f" {a['status'] or '-':<8} {score:>5}  {(a['created'] or '')[:10]}"
        return short, f"{a['title'] or '?'} @ {a['company'] or '?'}", suffix

    rows = [cells(a) for a in apps]
    tail = max(len(r[2]) for r in rows)
    room = max(16, con.size.width - 25 - tail)
    con.print(f"[bold]{'application':<24} {'role':<{room}}{'status':>9}{'match':>6}  created[/]")
    for short, role, suffix in rows:
        shown = role if len(role) <= room else role[: room - 1] + "."
        con.print(f"{short:<24} {shown:<{room}}{suffix}")


@app.command()
def status(app_id: str, new_status: str = typer.Argument(..., help=" | ".join(store.STATUSES))):
    """Update an application's status."""
    if new_status not in store.STATUSES:
        raise typer.BadParameter(f"Use one of {store.STATUSES}")
    store.upsert(store.resolve(app_id).name, status=new_status)
    con.print("[green]Updated[/]")


@app.command()
def ui(port: int = 8501):
    """Launch the web UI."""
    script = Path(__file__).with_name("ui.py")
    # Skip Streamlit's first-run "enter your email" prompt.
    creds = Path.home() / ".streamlit" / "credentials.toml"
    if not creds.exists():
        creds.parent.mkdir(parents=True, exist_ok=True)
        creds.write_text('[general]\nemail = ""\n', encoding="utf-8")
    con.print(f"[green]Starting web UI at http://localhost:{port}[/]  (Ctrl+C to stop)")
    proc = subprocess.run([sys.executable, "-m", "streamlit", "run", str(script), "--server.port", str(port),
                           "--browser.gatherUsageStats", "false"], check=False)
    raise typer.Exit(proc.returncode)


if __name__ == "__main__":
    app()
