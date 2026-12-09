from __future__ import annotations

from pathlib import Path

import yaml

from . import prompts
from .config import profile_path
from .llm import LLM, structured
from .models import Profile
from .utils import slugify


def pdf_to_text(path: str | Path) -> str:
    import pymupdf

    with pymupdf.open(path) as doc:
        text = "\n".join(page.get_text("text") for page in doc)
        links = sorted({link["uri"] for page in doc for link in page.get_links() if link.get("uri")})
    if links:
        text += "\n\nLinks found in PDF:\n" + "\n".join(links)
    return text


def assign_ids(profile: Profile) -> Profile:
    """Give every role and bullet a stable, unique, human-readable id."""
    seen: set[str] = set()
    for kind, roles in (("exp", profile.experience), ("proj", profile.projects)):
        for i, role in enumerate(roles, 1):
            rid = role.id or f"{slugify(role.organization, 20)}-{kind}{i}"
            while rid in seen:
                rid += "x"
            role.id = rid
            seen.add(rid)
            for j, b in enumerate(role.bullets, 1):
                bid = b.id or f"{rid}-b{j}"
                while bid in seen:
                    bid += "x"
                b.id = bid
                seen.add(bid)
    return profile


def import_resume(llm: LLM, source: str | Path) -> Profile:
    source = Path(source)
    text = pdf_to_text(source) if source.suffix.lower() == ".pdf" else source.read_text(encoding="utf-8")
    profile = structured(llm, prompts.PROFILE_EXTRACT, f"RESUME TEXT:\n{text}", Profile, max_tokens=12000)
    return assign_ids(profile)


def save_profile(profile: Profile, path: Path | None = None) -> Path:
    path = path or profile_path()
    data = profile.model_dump(mode="json")
    path.write_text(
        "# Master profile - edit freely. Keep ids stable; add facts to extra_notes.\n"
        + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100),
        encoding="utf-8",
    )
    return path


def load_profile(path: Path | None = None) -> Profile:
    path = path or profile_path()
    if not path.exists():
        raise FileNotFoundError(f"No profile at {path}. Run: tailor init <resume.pdf>")
    return assign_ids(Profile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))))


def profile_for_prompt(profile: Profile) -> str:
    return yaml.safe_dump(profile.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=120)


CODE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org")


def profile_warnings(profile: Profile) -> list[str]:
    """Online-presence gaps: hiring managers look candidates up, so missing links cost interviews."""
    links = [link.lower() for link in profile.links]
    out = []
    if not profile.email:
        out.append("No email address in the profile - employers need a way to reach you.")
    if not any("linkedin.com" in link for link in links):
        out.append("No LinkedIn link - most hiring managers look you up there; add your profile URL to `links`.")
    if not any(host in link for link in links for host in CODE_HOSTS):
        out.append("No GitHub/GitLab link - for technical roles, public code is often checked before an interview.")
    if not any("linkedin.com" not in link and not any(host in link for host in CODE_HOSTS) for link in links):
        out.append("No portfolio or personal site - a page showing your work helps, especially for remote roles.")
    return out
