from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from . import pipeline, store
from .config import profile_path
from .llm import get_provider, provider_status

app = typer.Typer(help="Research a company and tailor your resume + cover letter.", no_args_is_help=True)
con = Console()

ProviderOpt = typer.Option(None, "--provider", "-p", help="claude | gemini | deepseek (default: DEFAULT_PROVIDER)")
ModelOpt = typer.Option(None, "--model", "-m", help="Override the provider's model")


@app.command()
def providers():
    """Show which auth each provider will use."""
    t = Table("provider", "auth", "ready")
    for name, (mode, ok) in provider_status().items():
        t.add_row(name, mode, "[green]yes[/]" if ok else "[red]no[/]")
    con.print(t)
    con.print("[dim]claude: your `claude` login (CLAUDE_AUTH=oauth|cli|api)"
              "  gemini: your Google account (GEMINI_AUTH=oauth|api)[/]")


@app.command()
def login(provider: str = typer.Argument("gemini", help="gemini | claude")):
    """Sign in with your Google account (Gemini), or check your Claude Code login."""
    if provider.lower().startswith("g"):
        from .llm.gemini_oauth import creds_file, login as google_login

        creds = google_login(log=con.print)
        con.print(f"[green]Signed in as a Google account[/] ({creds_file()})")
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
         provider: Optional[str] = ProviderOpt, model: Optional[str] = ModelOpt,
         force: bool = typer.Option(False, "--force", help="Overwrite existing profile.yaml")):
    """Import your resume into profile.yaml (your editable master profile)."""
    from .profile import import_resume, save_profile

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


@app.command()
def apply(job: str = typer.Argument("", help="Job posting URL (or omit and use --jd-file)"),
          jd_file: Optional[Path] = typer.Option(None, "--jd-file", "-f", exists=True, help="Job description text file"),
          website: str = typer.Option("", "--website", "-w", help="Company website (auto-detected if omitted)"),
          company: str = typer.Option("", "--company", "-c", help="Company name if the posting omits it"),
          instructions: str = typer.Option("", "--note", "-n", help="Extra instructions, e.g. 'emphasise leadership'"),
          no_research: bool = typer.Option(False, "--no-research", help="Skip web research"),
          no_review: bool = typer.Option(False, "--no-review", help="Skip LLM review pass (rule checks still run)"),
          review_provider: Optional[str] = typer.Option(None, "--review-provider", help="Use a different LLM to review"),
          provider: Optional[str] = ProviderOpt, model: Optional[str] = ModelOpt):
    """Research the company and generate a tailored resume + cover letter."""
    text = jd_file.read_text(encoding="utf-8") if jd_file else ""
    if not job and not text:
        con.print("[red]Give a job URL or --jd-file[/]")
        raise typer.Exit(1)
    llm = get_provider(provider, model)
    rev = get_provider(review_provider) if review_provider else None
    folder = pipeline.run(llm, jd_url=job, jd_text=text, website=website, company=company,
                          skip_research=no_research,
                          deep_review=not no_review, instructions=instructions, review_llm=rev,
                          log=lambda m: con.print(m))
    con.print(Markdown((folder / "review.md").read_text(encoding="utf-8")))
    con.print(f"\n[bold green]Files in {folder}[/]")


@app.command()
def regen(app_id: str = typer.Argument(..., help="Application folder (or unique part of its name)"),
          what: str = typer.Argument(..., help="research | resume | letter"),
          instructions: str = typer.Option("", "--note", "-n"),
          provider: Optional[str] = ProviderOpt, model: Optional[str] = ModelOpt):
    """Regenerate one part of an application (with optional new instructions)."""
    folder = store.resolve(app_id)
    pipeline.regenerate(folder, get_provider(provider, model), what, instructions, log=lambda m: con.print(m))
    con.print(f"[green]Regenerated {what} in {folder}[/]")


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
        role = role if len(role) <= room else role[: room - 1] + "."
        con.print(f"{short:<24} {role:<{room}}{suffix}")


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
    subprocess.run([sys.executable, "-m", "streamlit", "run", str(script), "--server.port", str(port),
                    "--browser.gatherUsageStats", "false"])


if __name__ == "__main__":
    app()
