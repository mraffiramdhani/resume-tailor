"""Streamlit web UI.  Run with:  tailor ui   (or: streamlit run src/tailor/ui.py)"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import streamlit as st
import yaml

from tailor import pipeline, store
from tailor.config import env, profile_path
from tailor.llm import get_provider, provider_status
from tailor.models import CoverLetter, Profile, ResumeDoc, TBullet
from tailor.profile import assign_ids, import_resume, save_profile

st.set_page_config(page_title="Resume Tailor", page_icon="📄", layout="wide")

# ---------------- Sidebar: provider ----------------
with st.sidebar:
    st.title("📄 Resume Tailor")
    status = provider_status()
    names = list(status)
    default = env("DEFAULT_PROVIDER", "claude")
    provider = st.selectbox(
        "LLM provider", names, index=names.index(default) if default in names else 0,
        format_func=lambda n: f"{n} - {status[n][0]} {'(ready)' if status[n][1] else '(not signed in)'}")
    model = st.text_input("Model override (optional)", "")
    review_provider = st.selectbox("Review with (2nd opinion)", ["same"] + names)

    st.divider()
    st.caption("**Sign-in**")
    claude_mode, claude_ok = status["claude"]
    st.caption(("✅ " if claude_ok else "⚠️ ") + f"Claude: {claude_mode}")
    if not claude_ok:
        st.caption("Run `claude` once in a terminal to log in.")
    gemini_mode, gemini_ok = status["gemini"]
    st.caption(("✅ " if gemini_ok else "⚠️ ") + f"Gemini: {gemini_mode}")
    if not gemini_ok:
        if st.button("Sign in with Google", use_container_width=True):
            from tailor.llm.gemini_oauth import creds_file, login as google_login

            try:
                with st.spinner("Waiting for you to finish in the browser..."):
                    google_login(log=lambda m: st.write(m))
                st.success(f"Signed in. Credentials: {creds_file()}")
                st.rerun()
            except Exception as e:  # noqa: BLE001
                st.error(f"Sign-in failed: {e}")
    st.divider()
    st.caption("Profile: " + str(profile_path()))


def llm():
    return get_provider(provider, model or None)


tab_new, tab_apps, tab_profile = st.tabs(["✨ New application", "📂 Applications", "👤 Profile"])

# ---------------- Profile ----------------
with tab_profile:
    st.subheader("Master profile")
    st.write("Import your resume PDF once, then edit the YAML. Everything generated is grounded in this file.")
    up = st.file_uploader("Resume PDF", type=["pdf", "md", "txt"])
    if up and st.button("Import resume", type="primary"):
        with tempfile.NamedTemporaryFile(delete=False, suffix=Path(up.name).suffix) as f:
            f.write(up.getvalue())
        with st.spinner(f"Extracting with {provider}..."):
            prof = import_resume(llm(), f.name)
        save_profile(prof)
        st.success("Profile imported. Review it below.")
    if profile_path().exists():
        txt = st.text_area("profile.yaml", profile_path().read_text(encoding="utf-8"), height=600)
        if st.button("Save profile"):
            try:
                prof = assign_ids(Profile.model_validate(yaml.safe_load(txt)))
                save_profile(prof)
                st.success("Saved.")
            except Exception as e:
                st.error(f"Invalid profile: {e}")
    else:
        st.info("No profile yet - upload your resume above.")

# ---------------- New application ----------------
with tab_new:
    st.subheader("Tailor for a new job")
    if not profile_path().exists():
        st.warning("Create your profile first (Profile tab).")
    c1, c2 = st.columns(2)
    jd_url = c1.text_input("Job posting URL")
    website = c2.text_input("Company website (optional, auto-detected)")
    company = st.text_input("Company name (only if the posting doesn't say)", "")
    jd_text = st.text_area("...or paste the job description", height=220)
    note = st.text_input("Extra instructions (optional)", placeholder="e.g. emphasise leadership, keep to one page")
    c3, c4 = st.columns(2)
    skip_research = c3.checkbox("Skip web research")
    deep_review = c4.checkbox("LLM truthfulness review", value=True)
    if st.button("🚀 Research & tailor", type="primary", disabled=not (jd_url or jd_text)):
        with st.status("Working...", expanded=True) as status:
            try:
                rev = None if review_provider == "same" else get_provider(review_provider)
                folder = pipeline.run(llm(), jd_url=jd_url, jd_text=jd_text, website=website, company=company,
                                      skip_research=skip_research, deep_review=deep_review,
                                      instructions=note, review_llm=rev, log=st.write)
                st.session_state["selected"] = folder.name
                status.update(label=f"Done: {folder.name}", state="complete")
                st.success("Open the Applications tab to review, edit and download.")
            except Exception as e:
                status.update(label="Failed", state="error")
                st.exception(e)

# ---------------- Applications ----------------
with tab_apps:
    apps = store.list_apps()
    if not apps:
        st.info("No applications yet.")
    else:
        ids = [a["id"] for a in apps]
        sel = st.session_state.get("selected")
        app_id = st.selectbox(
            "Application", ids, index=ids.index(sel) if sel in ids else 0,
            format_func=lambda i: next(f"{a['company']} - {a['title']} ({a['status']}, {a['created'][:10]})"
                                       for a in apps if a["id"] == i))
        folder = store.resolve(app_id)
        row = next(a for a in apps if a["id"] == app_id)

        c1, c2, c3 = st.columns([1, 1, 2])
        new_status = c1.selectbox("Status", store.STATUSES, index=store.STATUSES.index(row["status"] or "draft"))
        if new_status != row["status"]:
            store.upsert(app_id, status=new_status)
        c2.metric("Must-have coverage", f"{row['score'] or 0:.0f}%")
        c3.caption(f"Folder: {folder}")

        dl = st.columns(4)
        for col, fn in zip(dl, ["resume.pdf", "resume.docx", "cover_letter.pdf", "cover_letter.docx"]):
            p = folder / fn
            if p.exists():
                col.download_button(f"⬇ {fn}", p.read_bytes(), file_name=f"{app_id}-{fn}", key=f"dl-{fn}")

        t_brief, t_res, t_cl, t_rev, t_match, t_jd = st.tabs(
            ["Research brief", "Resume", "Cover letter", "Review", "Match report", "Job posting"])

        def md(name):
            p = folder / name
            return p.read_text(encoding="utf-8") if p.exists() else "_not available_"

        with t_brief:
            st.markdown(md("research_brief.md"))

        with t_res:
            resume = store.load(folder, "resume.json", ResumeDoc)
            with st.form("resume_form"):
                resume.headline = st.text_input("Headline", resume.headline)
                resume.summary = st.text_area("Summary", resume.summary, height=100)
                skills = st.text_area("Skills (one per line)", "\n".join(resume.skills), height=120)
                for sec_name in ("experience", "projects"):
                    for i, e in enumerate(getattr(resume, sec_name)):
                        txt = st.text_area(f"{e.heading} - {e.subheading} ({e.dates}) - one bullet per line",
                                           "\n".join(b.text for b in e.bullets), key=f"{sec_name}-{i}",
                                           height=40 + 28 * max(1, len(e.bullets)))
                        lines = [l.strip() for l in txt.splitlines() if l.strip()]
                        e.bullets = [TBullet(source_id=e.bullets[j].source_id if j < len(e.bullets) else "manual",
                                             text=l) for j, l in enumerate(lines)]
                if st.form_submit_button("💾 Save & re-export", type="primary"):
                    resume.skills = [s.strip() for s in skills.splitlines() if s.strip()]
                    store.save(folder, "resume.json", resume)
                    pipeline.review(folder, None)
                    pipeline.export(folder)
                    st.success("Saved and exported.")
            with st.expander("Raw JSON (advanced)"):
                st.code(json.dumps(json.loads(md("resume.json")), indent=2), language="json")
            note_r = st.text_input("Regenerate resume with instructions", key="nr")
            if st.button("🔁 Regenerate resume"):
                with st.spinner("Regenerating..."):
                    pipeline.regenerate(folder, llm(), "resume", note_r, log=lambda m: None)
                st.rerun()

        with t_cl:
            letter = store.load(folder, "cover_letter.json", CoverLetter)
            if letter:
                with st.form("cl_form"):
                    g = st.text_input("Greeting", letter.greeting)
                    body = st.text_area("Body (blank line between paragraphs)", "\n\n".join(letter.paragraphs),
                                        height=380)
                    cl = st.text_input("Closing", letter.closing)
                    st.caption(f"{len(body.split())} words")
                    if st.form_submit_button("💾 Save & re-export", type="primary"):
                        paras = [p.strip() for p in body.split("\n\n") if p.strip()]
                        store.save(folder, "cover_letter.json", CoverLetter(greeting=g, paragraphs=paras, closing=cl))
                        pipeline.review(folder, None)
                        pipeline.export(folder)
                        st.success("Saved and exported.")
            note_c = st.text_input("Regenerate letter with instructions", key="nc")
            if st.button("🔁 Regenerate cover letter"):
                with st.spinner("Regenerating..."):
                    pipeline.regenerate(folder, llm(), "letter", note_c, log=lambda m: None)
                st.rerun()

        with t_rev:
            st.markdown(md("review.md"))
            if st.button("Run LLM review again"):
                with st.spinner("Reviewing..."):
                    pipeline.review(folder, llm())
                st.rerun()

        with t_match:
            st.markdown(md("match_report.md"))

        with t_jd:
            st.text(md("jd_raw.txt"))
            if st.button("🔁 Redo company research"):
                with st.spinner("Researching..."):
                    pipeline.regenerate(folder, llm(), "research", log=lambda m: None)
                st.rerun()
