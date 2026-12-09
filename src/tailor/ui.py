"""Streamlit web UI.  Run with:  tailor ui   (or: streamlit run src/tailor/ui.py)"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml
from pydantic import ValidationError

from tailor import gaps, jobs, outreach, pipeline, store
from tailor.config import env, profile_path
from tailor.llm import get_provider, provider_status
from tailor.models import CompanyResearch, CoverLetter, JobPosting, Outreach, Profile, ResumeDoc, TBullet
from tailor.profile import assign_ids, import_resume, load_profile, profile_warnings, save_profile

st.set_page_config(page_title="Resume Tailor", page_icon="📄", layout="wide")
# Neo-brutalist look: colours, fonts and square corners come from .streamlit/config.toml; ui.css adds the thick
# outlines and hard offset shadows, scoped to the keyed containers below (nb-side, nb-tabs, nb-card-*).
st.html(Path(__file__).with_name("ui.css"))

# ---------------- Sidebar: provider ----------------
with st.sidebar, st.container(key="nb-side"):
    st.title("Resume Tailor")
    status = provider_status()
    names = list(status)
    default = env("DEFAULT_PROVIDER", "claude")
    provider = st.selectbox(
        "LLM provider", names, index=names.index(default) if default in names else 0,
        format_func=lambda n: f"{n} - {status[n][0]} {'(ready)' if status[n][1] else '(not signed in)'}")
    model = st.text_input("Model override (optional)", "")
    review_provider = st.selectbox("Review with (2nd opinion)", ["same", *names])

    st.divider()
    st.caption("**Sign-in**")
    claude_mode, claude_ok = status["claude"]
    st.caption(("✅ " if claude_ok else "⚠️ ") + f"Claude: {claude_mode}")
    if not claude_ok:
        st.caption("Run `claude` once in a terminal to log in.")
    gemini_mode, gemini_ok = status["gemini"]
    st.caption(("✅ " if gemini_ok else "⚠️ ") + f"Gemini: {gemini_mode}")
    if not gemini_ok:
        st.caption("Install the Antigravity CLI (`agy`), then run `tailor login gemini` in a terminal.")
    st.divider()
    st.caption("Profile: " + str(profile_path()))


def llm():
    return get_provider(provider, model or None)


tab_new, tab_find, tab_apps, tab_profile = st.tabs(
    ["✨ New application", "🔎 Find jobs", "📂 Applications", "👤 Profile"], key="nb-tabs")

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
            except (yaml.YAMLError, ValidationError) as e:
                st.error(f"Invalid profile: {e}")
        try:
            for w in profile_warnings(load_profile()):
                st.warning(w)
        except (yaml.YAMLError, ValidationError):
            pass  # a hand-edited file that does not parse; the editor above shows its text
    else:
        st.info("No profile yet - upload your resume above.")

# ---------------- New application ----------------
with tab_new:
    st.subheader("Tailor for a new job")
    if not profile_path().exists():
        st.warning("Create your profile first (Profile tab).")
    with st.container(border=True, key="nb-card-new"):
        c1, c2 = st.columns(2)
        jd_url = c1.text_input("Job posting URL")
        website = c2.text_input("Company website (optional, auto-detected)")
        company = st.text_input("Company name (only if the posting doesn't say)", "")
        jd_text = st.text_area("...or paste the job description", height=220)
        note = st.text_input("Extra instructions (optional)",
                             placeholder="e.g. emphasise leadership, keep to one page")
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
            except Exception as e:  # noqa: BLE001 - surface any pipeline failure in the UI
                status.update(label="Failed", state="error")
                st.exception(e)

# ---------------- Find jobs ----------------
with tab_find:
    st.subheader("Find jobs that match your profile")
    try:
        me = load_profile() if profile_path().exists() else None
    except (yaml.YAMLError, ValidationError):
        me = None
    if me is None:
        st.warning("Create a valid profile first (Profile tab).")
    else:
        with st.container(border=True, key="nb-card-find"), st.form("find_form", border=False):
            f1, f2 = st.columns(2)
            titles_in = f1.text_input("Job titles (comma-separated)", ", ".join(jobs.target_titles(me)))
            location_in = f2.text_input("Country", jobs.country(me.location), help="Leave empty to search anywhere")
            sources_in = st.pills("Sources", list(jobs.SOURCES), selection_mode="multi",
                                  default=jobs.default_sources(), key="nb-pills-sources")
            f3, f4, f5 = st.columns(3, vertical_alignment="bottom")
            remote_in = f3.checkbox("Include remote roles", value=True)
            min_score_in = f4.number_input("Minimum match score", 0, 100, 30, step=5)
            check_in = f5.number_input("LLM fit check of the top N (0 = off)", 0, 40, 0)
            search = st.form_submit_button("Search job boards", type="primary", icon=":material/travel_explore:")
        if search:
            with st.status("Searching job boards...", expanded=True) as find_status:
                try:
                    found = jobs.find_jobs(
                        me, titles=[t for t in titles_in.split(",") if t.strip()], location=location_in,
                        remote=remote_in, sources=sources_in or None, min_score=int(min_score_in),
                        llm=llm() if check_in else None, check=int(check_in), log=st.write)
                    find_status.update(label=f"Found {len(found)} matching postings", state="complete",
                                       expanded=False)
                except Exception as e:  # noqa: BLE001 - surface any crawl failure in the UI
                    find_status.update(label="Search failed", state="error")
                    st.exception(e)

        saved = store.list_jobs()
        if not saved:
            st.info("No saved matches yet - search above.")
        else:
            table = pd.DataFrame([{
                "id": r["id"], "match": r["score"], "fit": r["fit"], "title": r["title"], "company": r["company"],
                "location": r["location"], "source": r["source"], "url": r["url"],
                "why": r["fit_reason"] or ", ".join(r["matched"]), "actions": ["Tailor", "Ignore"],
            } for r in saved])
            st.dataframe(
                table, hide_index=True, key="jobs_table", alt="Saved job postings ranked by match with your profile",
                column_config={
                    "id": None,
                    "match": st.column_config.ProgressColumn("Match", min_value=0, max_value=100, format="%d"),
                    "fit": st.column_config.NumberColumn("LLM fit", format="%d"),
                    "url": st.column_config.LinkColumn("Posting", display_text="Open"),
                    "why": st.column_config.TextColumn("Why", width="large"),
                    "actions": st.column_config.ButtonColumn("Actions", key="job_action"),
                })
            click = st.session_state.get("job_action")
            if click is not None:
                picked = saved[click.row]
                if click.label == "Ignore":
                    store.update_job(picked["id"], status="ignored")
                    st.rerun()
                with st.status(f"Tailoring for {picked['title']} @ {picked['company']}...", expanded=True) as run:
                    try:
                        rev = None if review_provider == "same" else get_provider(review_provider)
                        folder = pipeline.run_job(llm(), picked["id"], review_llm=rev, log=st.write)
                        st.session_state["selected"] = folder.name
                        run.update(label=f"Done: {folder.name}", state="complete")
                        st.success("Open the Applications tab to review, edit and download.")
                    except Exception as e:  # noqa: BLE001 - surface any pipeline failure in the UI
                        run.update(label="Failed", state="error")
                        st.exception(e)

            if st.toggle("Show skill gaps across saved matches", key="show_gaps"):
                report = gaps.skill_gaps(me, gaps.saved_postings())
                st.caption(f"{report.postings} saved postings from {report.companies} companies. Used one of these? "
                           "Add it to your profile (skills, or a bullet that shows it). Never used it? "
                           "It is a candidate to learn.")
                labels = {"missing": "not in profile", "unlisted": "in profile, not a listed skill",
                          "yours": "your field", "other": "other field"}
                share_col = st.column_config.ProgressColumn("Companies", min_value=0, max_value=100, format="%d%%")
                g1, g2 = st.columns([3, 2])
                with g1:
                    st.markdown("**Asked for, but not among your skills**")
                    if report.gaps:
                        st.dataframe(pd.DataFrame([{
                            "term": g.term, "share": 100 * g.companies / report.companies,
                            "profile": labels[g.status], "example": g.example} for g in report.gaps]),
                            hide_index=True, alt="Skills and tools the saved postings ask for that the profile lacks",
                            column_config={"share": share_col, "example": st.column_config.TextColumn(width="large")})
                    else:
                        st.success("No skill used by 10%+ of the companies is missing from your profile.")
                    if report.degrees:
                        st.markdown("**Fields of study asked for**")
                        st.dataframe(pd.DataFrame([{
                            "field": g.term, "share": 100 * g.companies / report.companies,
                            "profile": labels[g.status]} for g in report.degrees]),
                            hide_index=True, alt="Fields of study the saved postings ask for",
                            column_config={"share": share_col})
                with g2:
                    st.markdown("**Your skills by demand**")
                    st.dataframe(pd.DataFrame([{"skill": s, "share": 100 * n / report.companies}
                                               for s, n in report.strengths]),
                                 hide_index=True, alt="Profile skills ranked by how many companies ask for them",
                                 column_config={"share": share_col})
                if report.soft:
                    st.markdown("**Soft skills companies ask for** - shown by what a bullet says you did, not claimed")
                    st.dataframe(pd.DataFrame([{
                        "soft skill": s.skill, "share": 100 * s.companies / report.companies,
                        "shown in your profile by": s.shown_by or "nothing yet - add a bullet with an example",
                        "asked like": s.example} for s in report.soft]),
                        hide_index=True, alt="Soft skills the saved postings ask for and the profile bullets that show them",
                        column_config={"share": share_col,
                                       "shown in your profile by": st.column_config.TextColumn(width="large")})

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
        for col, fn in zip(dl, ["resume.pdf", "resume.docx", "cover_letter.pdf", "cover_letter.docx"], strict=True):
            p = folder / fn
            if p.exists():
                col.download_button(f"⬇ {fn}", p.read_bytes(), file_name=f"{app_id}-{fn}", key=f"dl-{fn}")

        t_brief, t_res, t_cl, t_rev, t_match, t_prep, t_reach, t_jd = st.tabs(
            ["Research brief", "Resume", "Cover letter", "Review", "Match report", "Interview prep", "Outreach",
             "Job posting"])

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
                        lines = [line.strip() for line in txt.splitlines() if line.strip()]
                        e.bullets = [TBullet(source_id=e.bullets[j].source_id if j < len(e.bullets) else "manual",
                                             text=line) for j, line in enumerate(lines)]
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

        with t_prep:
            prep_md = folder / "interview_prep.md"
            if prep_md.exists():
                st.download_button("⬇ interview_prep.md", prep_md.read_bytes(), file_name=f"{app_id}-interview_prep.md",
                                   key="dl-prep")
                st.markdown(prep_md.read_text(encoding="utf-8"))
            else:
                st.caption("Likely questions with STAR answers from your profile, a 60-second pitch, questions to ask "
                           "them and a checklist for the video call.")
            note_p = st.text_input("Instructions for the prep (optional), e.g. 'technical round with the CTO'",
                                   key="np")
            if st.button("🔁 Redo interview prep" if prep_md.exists() else "🎤 Prepare for the interview",
                         type="secondary" if prep_md.exists() else "primary"):
                with st.spinner("Preparing..."):
                    pipeline.interview_prep(folder, llm(), note_p, log=lambda m: None)
                st.rerun()

        with t_reach:
            sent = store.load(folder, "outreach.json", Outreach)
            job = store.load(folder, "jd.json", JobPosting)
            if sent and job:
                warns = outreach.check(load_profile(), job, store.load(folder, "research.json", CompanyResearch), sent)
                for key, label, text in (
                        ("connection_note", f"LinkedIn connection note ({len(sent.connection_note)}/"
                                            f"{outreach.NOTE_LIMIT} characters)", sent.connection_note),
                        ("referral_message", f"Message to someone at {job.company} (about the team, or a referral)",
                         sent.referral_message),
                        ("follow_up_email", "Follow-up email, about a week after applying",
                         f"Subject: {sent.follow_up_subject}\n\n{sent.follow_up_email}")):
                    st.markdown(f"**{label}**")
                    st.code(text, language=None, wrap_lines=True)
                    for w in warns.get(key, []):
                        st.warning(w)
            else:
                st.caption("A LinkedIn connection note, a message asking someone at the company about the team or a "
                           "referral, and a follow-up email - written from your profile and the research.")
            note_o = st.text_input("Instructions (optional), e.g. 'we met at JSConf Asia'", key="no")
            if st.button("🔁 Rewrite outreach" if sent else "✉️ Write outreach messages",
                         type="secondary" if sent else "primary"):
                with st.spinner("Writing..."):
                    pipeline.reach_out(folder, llm(), note_o, log=lambda m: None)
                st.rerun()

        with t_jd:
            st.text(md("jd_raw.txt"))
            if st.button("🔁 Redo company research"):
                with st.spinner("Researching..."):
                    pipeline.regenerate(folder, llm(), "research", log=lambda m: None)
                st.rerun()
