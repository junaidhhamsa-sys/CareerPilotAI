"""Local Streamlit dashboard for CareerPilotAI.

Run from the project root:
    streamlit run dashboard/streamlit_app.py

This app never submits an application. The Refresh Jobs button runs
the same local discovery pipeline as the CLI and writes only local SQLite and
JSON state. Manual sources are registered here for human access; this page
never tries to bypass a login, bot check or site restriction.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

try:
    from careerpilot.dashboard import POSTING_WINDOWS, load_dashboard_rows, load_dashboard_summary  # noqa: E402
except ImportError:
    # A Streamlit server started before these metrics were added can keep the
    # old module cached in sys.modules. Reload it from disk instead of dropping
    # the source, job and manual-import features that depend on it.
    import careerpilot.dashboard as _dashboard_module

    importlib.reload(_dashboard_module)
    from careerpilot.dashboard import POSTING_WINDOWS, load_dashboard_rows, load_dashboard_summary  # noqa: E402
from careerpilot.discovery import EXPERIENCE_CATEGORIES, PRIORITY_AGE_DAYS  # noqa: E402
from careerpilot.manual import import_manual_jobs  # noqa: E402
from careerpilot.preparation import MATERIAL_FIELDS, export_markdown, prepare_materials  # noqa: E402
import careerpilot.refresh as _refresh_module  # noqa: E402
from careerpilot.sources import apply_enabled_overrides, load_sources  # noqa: E402
from careerpilot.storage import JobStore, TRACKING_STAGES  # noqa: E402

# Streamlit reruns the app script, but may keep the pre-scoring refresh module.
# Only reload the project's own cached module when its exports are missing.
if (not all(hasattr(_refresh_module, name) for name in ("HIGH_MATCH_MIN", "refresh_jobs", "score_stored_jobs"))
        and Path(_refresh_module.__file__).resolve() == PROJECT_ROOT / "careerpilot" / "refresh.py"):
    importlib.reload(_refresh_module)
from careerpilot.refresh import HIGH_MATCH_MIN, refresh_jobs, score_stored_jobs  # noqa: E402

DB_PATH = Path(os.getenv("CAREEPILOT_DB", PROJECT_ROOT / "data" / "careerpilot.sqlite3"))
CONFIG_PATH = PROJECT_ROOT / "config" / "sources.json"
CV_PATH = PROJECT_ROOT / "resume" / "cv.txt"
PROFILE_PATH = PROJECT_ROOT / "resume" / "profile.json"
VERIFIED_PROFILE = DB_PATH.parent / "verified-candidate.json"
IT_SECTIONS = {"All IT Jobs", "All Experience Levels", "Fresh Graduate Jobs", "Entry-Level Jobs", "Recent Jobs", "Unknown Posting Dates", "Job Categories"}
SCORE_LIMIT = 10
# Public hosted demo: read-only, no local model and no private data.
DEMO = os.getenv("CAREERPILOT_DEMO") == "1"
STATE_PATH = DB_PATH.parent / "last_refresh.json"
ROLE_SECTIONS = {
    "AI and Machine Learning": {"AI"},
    "Data Science and Analytics": {"Data", "Business Analysis"},
    "Software Development": {"Software"},
    "Software Testing": {"QA"},
    "IT Support and Cloud": {"IT Support", "Cloud / DevOps", "Cybersecurity"},
}
ELIGIBILITY_SECTIONS = {"Highly Eligible": "A", "Eligibility Review": "B", "Stretch Opportunities": "C"}
EXPERIENCE_SECTIONS = {
    "Internships": {"Internship"},
    "Graduate Programmes": {"Fresher / graduate", "Trainee"},
    "Fresher Jobs": {"Fresher / graduate", "Entry level"},
    "0–1 Year Experience": {"0-1 years", "1 year"},
}
GENAI_TITLE = re.compile(r"\b(?:generative ai|genai|llm|rag|agentic ai|ai agents?|chatbot|conversational ai|prompt engineer|ai automation)\b", re.I)


def _load_refresh_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _web_link(value: str) -> str | None:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme in {"https", "http"} and parsed.hostname and not parsed.username:
        return value
    return None


st.set_page_config(page_title="CareerPilotAI", page_icon="🧭", layout="wide")
st.title("CareerPilotAI — UAE early-career roles")
st.caption(
    "Local-only dashboard. Automatic submission is disabled; the Refresh Jobs "
    "button only searches free public feeds and official career pages."
)

outcome = st.session_state.pop("refresh_outcome", None)
refresh_error = st.session_state.pop("refresh_error", None)
manual_message = st.session_state.pop("manual_message", None)
manual_error = st.session_state.pop("manual_error", None)
score_result = st.session_state.pop("score_result", None)
score_error = st.session_state.pop("score_error", None)
if refresh_error:
    st.error(f"Refresh failed: {refresh_error}")
if manual_error:
    st.error(manual_error)
if manual_message:
    st.success(manual_message)
if score_error:
    st.error(score_error)
if score_result is not None:
    st.success(f"Scored {score_result} stored job(s) locally.")
if outcome:
    st.success(
        f"Refresh complete — eligible: {outcome['eligible_jobs']} | "
        f"new: {outcome['new_jobs']} | expired removed: {outcome['expired_removed']}"
    )
    st.caption("Applications submitted: 0")

store = JobStore(DB_PATH)
if not store.list_sources():
    store.upsert_sources(load_sources(CONFIG_PATH))


@st.cache_resource(ttl=6 * 60 * 60, show_spinner="Collecting live UAE vacancies. The first load can take a few minutes...")
def _demo_refresh() -> None:
    refresh_jobs(CONFIG_PATH, DB_PATH)


if DEMO:
    st.info("Read-only demo. CV scoring, resume drafting and application tracking run only on a local install.")
    _demo_refresh()
state = _load_refresh_state()
all_rows = load_dashboard_rows(store, include_drafts=False, include_expired=True)
rows = [row for row in all_rows if row["verification_status"] != "confirmed_expired"]
summary = load_dashboard_summary(store, state=state, rows=rows)

with st.sidebar:
    st.subheader("Local job refresh")
    progress = st.progress(0.0, text="Discovery progress: not started")

    def _on_progress(update: dict) -> None:
        fraction = float(update.get("fraction") or 0.0)
        name = str(update.get("name") or "")
        progress.progress(
            max(0.0, min(1.0, fraction)),
            text=f"Discovery progress: {update.get('index', 0)}/{update.get('total', 0)} — {name}",
        )

    if not DEMO and st.button(
        "Refresh Jobs",
        type="primary",
        help="Search enabled automated sources and update SQLite without reading the CV",
    ):
        with st.spinner("Checking free job feeds and official career pages..."):
            try:
                result = refresh_jobs(CONFIG_PATH, DB_PATH, progress_callback=_on_progress)
            except Exception as exc:
                st.session_state["refresh_error"] = f"{type(exc).__name__}: {exc}"
            else:
                st.session_state["refresh_outcome"] = result
        st.rerun()

    if not DEMO and st.button(
        "Score Stored Jobs Locally",
        help=f"Score up to {SCORE_LIMIT} unscored jobs using the local CV and model; no job feeds are fetched",
        disabled=not any(not row["scored"] for row in rows),
    ):
        with st.spinner("Scoring stored jobs with the local model..."):
            try:
                st.session_state["score_result"] = score_stored_jobs(DB_PATH, CV_PATH, limit=SCORE_LIMIT)
            except FileNotFoundError:
                st.session_state["score_error"] = "No local CV text is available. Extract the CV locally before scoring."
            except Exception:
                st.session_state["score_error"] = "Local scoring failed. Check that the local model is running."
        st.rerun()

    refreshed_at = str(state.get("refreshed_at") or "not yet refreshed")
    st.caption(f"Last refreshed: {refreshed_at}")
    st.caption(f"Discovery progress: {summary['active_sources']} active / {summary['failed_sources']} failed sources")

    with st.expander("Discovery status", expanded=False):
        counts = state.get("source_counts") or {}
        if counts:
            st.dataframe(
                pd.DataFrame([
                    {"Source": name, "Eligible jobs": int(count)}
                    for name, count in sorted(counts.items())
                ]),
                width="stretch", hide_index=True,
            )
        else:
            st.caption("No source counts recorded yet. Run Refresh Jobs.")
        errors = state.get("errors") or []
        if errors:
            st.caption("Discovery errors:")
            for error in errors[:10]:
                st.caption(f"- {error}")
        else:
            st.caption("No discovery errors on the last refresh.")
        st.caption(f"Applications submitted: {state.get('applications_submitted', 0)}")
    if target := st.session_state.pop("dashboard_next_section", None):
        st.session_state["dashboard_section"] = target
    section = st.selectbox("Dashboard section", [
        "All Jobs", "All IT Jobs", "Job Categories", "All Experience Levels", "Fresh Graduate Jobs",
        "Entry-Level Jobs", "Recent Jobs", "Unknown Posting Dates", "Recommended Jobs", "Latest Jobs", "Priority Jobs", "High-match Jobs",
        *ROLE_SECTIONS, "Generative AI", *EXPERIENCE_SECTIONS, *ELIGIBILITY_SECTIONS,
        "Saved Jobs", "Resume Generator", "My Resumes", "Master Candidate Profile",
        "Application History", "Application Preparation", "Application Tracker", "Follow-up Manager",
        "Discovery Diagnostics",
    ] if not DEMO else [
        "All Jobs", "All IT Jobs", "Job Categories", "Recent Jobs", "Latest Jobs",
        *ROLE_SECTIONS, "Generative AI", *EXPERIENCE_SECTIONS, "Discovery Diagnostics",
    ], key="dashboard_section")

st.subheader("Discovery overview")
row1 = st.columns(4)
row1[0].metric("Total sources configured", summary["total_sources"])
row1[1].metric("Active sources", summary["active_sources"])
row1[2].metric("Failed sources", summary["failed_sources"])
row1[3].metric("Manual-only sources", summary["manual_sources"])
row2 = st.columns(4)
row2[0].metric("Total jobs discovered", summary["total_jobs"])
row2[1].metric("New jobs today", summary["discovered_today"])
row2[2].metric(f"Jobs posted within {PRIORITY_AGE_DAYS} days", summary["jobs_15_days"])
row2[3].metric(f"High-match jobs ({HIGH_MATCH_MIN}+)", summary["high_match_jobs"])
row3 = st.columns(3)
row3[0].metric("Jobs found on last run", summary["last_run_eligible_jobs"])
row3[1].metric("New jobs on last run", summary["new_jobs_last_run"])
row3[2].metric("Applications submitted", 0)
row4 = st.columns(4)
row4[0].metric("Verified jobs", summary["verified_jobs"])
row4[1].metric("Jobs with unknown dates", summary["unknown_date_jobs"])
row4[2].metric("Saved jobs", summary["saved_jobs"])
row4[3].metric("Application records", summary["application_records"])
recent = st.columns(2)
recent[0].metric("Jobs posted within 7 days", summary["jobs_7_days"])
recent[1].metric("Jobs posted within 30 days", summary["jobs_30_days"])
coverage = st.columns(4)
coverage[0].metric("Automatic sources", summary["total_sources"] - summary["manual_sources"])
coverage[1].metric("Highly eligible", sum(row["eligibility"] == "A" for row in rows))
coverage[2].metric("Jobs requiring eligibility review", sum(row["eligibility"] == "B" for row in rows))
coverage[3].metric("Stretch opportunities", sum(row["eligibility"] == "C" for row in rows))

if section in {"Application Tracker", "Follow-up Manager"}:
    from careerpilot.dashboard_tracker import show_tracker, show_followups

    if st.get_option("server.address") not in {"127.0.0.1", "::1"}:
        st.warning("Start Streamlit with --server.address 127.0.0.1 to open local tracking and follow-up data.")
        st.stop()
    if section == "Application Tracker":
        show_tracker(store, all_rows)
    else:
        show_followups(store)
    st.stop()

if section in {"Resume Generator", "My Resumes", "Master Candidate Profile"}:
    from careerpilot.tailored_resume import (PROFILE_FIELDS, approve_resume, generate_resume, load_master_profile,
                                           render_resume, save_resume_edit, save_verified_profile)

    st.subheader(section)
    if section == "Master Candidate Profile":
        profile = load_master_profile(CV_PATH, PROFILE_PATH, VERIFIED_PROFILE)
        st.caption("Review literal evidence from your local CV and profile. Confirm additions before saving. Your original CV is never modified.")
        with st.form("verified-profile"):
            edits = {key: st.text_area(label, value=profile.get(key, "")) for key, label in PROFILE_FIELDS.items()}
            confirmed_facts = st.checkbox("I verified that these details accurately describe my background.")
            if st.form_submit_button("Save verified facts"):
                if confirmed_facts:
                    save_verified_profile(VERIFIED_PROFILE, edits)
                    st.success("Verified details saved locally.")
                else:
                    st.warning("Confirm your details before saving.")
        st.stop()
    by_id = {row["id"]: row for row in all_rows}
    if section == "Resume Generator" and not by_id:
        st.info("Discover a vacancy first.")
        st.stop()
    selected = None
    if section == "Resume Generator":
        selected = st.selectbox("Resume vacancy", list(by_id), key="resume-job",
                                format_func=lambda i: f"{by_id[i]['title']} — {by_id[i]['company']} (#{i})")
        st.caption("Uses the job description stored from permitted sources. If it is incomplete, check the official posting before approving.")
        if st.button("Generate Tailored Resume", type="primary"):
            try:
                with st.spinner("Selecting verified experience with local Ollama…"):
                    generate_resume(store, selected, load_master_profile(CV_PATH, PROFILE_PATH, VERIFIED_PROFILE))
            except Exception:
                st.error("Resume generation failed. Check your local CV, verified profile and Ollama, then try again.")
    versions = store.list_resume_versions(selected, include_content=False)
    if not versions:
        st.info("No saved resume versions for this view.")
        st.stop()
    choices = {item["id"]: item for item in versions}
    picked = st.selectbox("Resume version", list(choices),
                          format_func=lambda i: f"{choices[i]['title']} — {choices[i]['company']} · v{choices[i]['version']} · {'Approved' if choices[i]['approved'] else 'Draft'}")
    version = store.get_resume_version(picked)
    with st.expander("Preview Resume", expanded=True):
        st.text(version["content"])
    if version.get("gaps"):
        st.caption("Requirements to review (not included in the resume)")
        st.text("\n".join(version["gaps"]) if isinstance(version["gaps"], list) else version["gaps"])
    if not version["approved"]:
        with st.form(f"resume-edit-{picked}"):
            edited = st.text_area("Edit Resume", value=version["content"], height=320)
            approve = st.checkbox("I reviewed this exact version and confirm all facts are accurate.")
            if st.form_submit_button("Save resume changes"):
                try:
                    save_resume_edit(store, picked, edited)
                    if approve:
                        approve_resume(store, picked)
                except Exception:
                    st.error("Could not save this resume version. Check the text and export dependencies.")
                else:
                    st.rerun()
    else:
        for fmt, mime in (("pdf", "application/pdf"), ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")):
            path = version.get(f"{fmt}_path")
            payload = Path(path).read_bytes() if path and Path(path).is_file() else render_resume(version["content"], fmt)
            st.download_button(f"Download {fmt.upper()}", payload, file_name=f"resume-{picked}.{fmt}", mime=mime)
    st.stop()

if section == "Application Preparation":
    st.subheader(section)
    st.caption("Draft and track locally. Nothing is sent. Review every claim before using these materials.")
    if not all_rows:
        st.info("Discover a vacancy first.")
        st.stop()
    by_id = {row["id"]: row for row in all_rows}
    selected = st.selectbox("Vacancy", list(by_id),
                            format_func=lambda i: f"{by_id[i]['title']} — {by_id[i]['company']} (#{i})")
    stage = store.tracking_stage(selected)
    if url := _web_link(by_id[selected]["application_url"]):
        st.link_button("Open Application Page", url)
    stages_available = tuple(s for s in TRACKING_STAGES if s != "Applied" or s == stage)
    if stage not in stages_available:
        stages_available += (stage,)
    new_stage = st.selectbox("Application stage", stages_available,
                             index=stages_available.index(stage),
                             key=f"tracking-{selected}")
    if st.button("Save application stage", disabled=new_stage == stage):
        store.record_tracking_stage(selected, new_stage)
        st.success("Local stage recorded. No application was sent.")
    confirmed = st.checkbox("I submitted this application manually and confirmed it with the employer.",
                            key=f"confirmed-applied-{selected}")
    if st.button("Mark as Applied", disabled=not confirmed or stage == "Applied"):
        store.record_tracking_stage(selected, "Applied", confirmed_submission=True)
        st.success("Your confirmed manual submission was recorded locally.")
    if stage in {"Applied", "Interview Scheduled", "Rejected", "Offer Received"}:
        st.warning("An outcome is already recorded for this vacancy. Check your history before applying again.")
    materials = store.get_application_materials(selected)
    if materials is None and st.button("Generate application materials", type="primary"):
        with st.spinner("Selecting CV evidence with local Ollama…"):
            try:
                prepare_materials(store, selected, CV_PATH.read_text(encoding="utf-8"))
            except FileNotFoundError:
                st.error("Local CV text is missing. Extract it locally before generating.")
            except Exception:
                st.error("Could not generate materials. Check local Ollama and try again; no draft was overwritten.")
            else:
                st.rerun()
    if materials is not None:
        st.caption("Edit and save below. Select text to copy it, or download the saved bundle.")
        with st.form(f"materials-{selected}"):
            edits = {key: st.text_area(label, value=materials.get(key, ""), height=160,
                                       max_chars=20000, key=f"material-{selected}-{key}")
                     for key, label in MATERIAL_FIELDS.items()}
            if st.form_submit_button("Save edits"):
                store.save_application_materials(selected, edits)
                materials = edits
                st.success("Edits saved locally.")
        st.download_button("Download saved materials", export_markdown(materials),
                           file_name=f"application-{selected}.md", mime="text/markdown")
    st.stop()

if section == "Discovery Diagnostics":
    st.subheader(section)
    st.metric("Raw records on last run", summary["raw_records"])
    stats = state.get("source_stats") or {}
    rejected = summary["rejections"]
    if rejected:
        st.dataframe(pd.DataFrame([
            {"Reason": reason.replace("_", " "), "Records": count}
            for reason, count in sorted(rejected.items(), key=lambda item: (-item[1], item[0]))
        ]), width="stretch", hide_index=True)
    else:
        st.caption("No rejection counts recorded on the last refresh.")
    if stats:
        st.dataframe(pd.DataFrame([
            {"Source": name, "Status": stat.get("status", ""),
             "Raw records": stat.get("raw_records", stat.get("fetched", 0)),
             "Accepted": stat.get("accepted", stat.get("eligible", 0)), "Verified": stat.get("verified", 0)}
            for name, stat in sorted(stats.items())
        ]), width="stretch", hide_index=True)
    st.stop()

if not DEMO:
    with st.expander("Source management", expanded=False):
        st.caption(
            f"{summary['total_sources']} sources configured: "
            f"{summary['enabled_sources']} enabled, {summary['manual_sources']} manual-only. "
            "Manual sources are never fetched automatically — open the official "
            "career page and import a real vacancy link below."
        )
        configured = store.list_sources()
        if configured:
            columns = st.columns(2)
            for index, source in enumerate(configured):
                label = f"{source['name']}"
                checked = columns[index % 2].checkbox(
                    label, value=source["enabled"], key=f"source-{source['name']}",
                    help=(
                        f"{source['category']} | {source['mode']} | {source['type']} | "
                        + (source["url"] or "no public URL recorded")
                    ),
                )
                if checked != source["enabled"]:
                    store.set_source_enabled(source["name"], checked)
                    st.rerun()
        else:
            st.caption("No sources configured yet.")

    with st.expander("Manual job link import", expanded=False):
        st.caption(
            "For portals that only permit human access. Paste details from a real "
            "vacancy; an unverified or non-public link is rejected and nothing is "
            "invented to fill missing fields."
        )
        url_input = st.text_input("Manual application URL")
        company_input = st.text_input("Company")
        title_input = st.text_input("Job title")
        location_input = st.text_input("Location")
        posted_input = st.date_input("Posted date (optional)", value=None)
        description_input = st.text_area("Description (optional)")
        if st.button("Import job link"):
            record = {
                "url": url_input,
                "company": company_input,
                "title": title_input,
                "location": location_input,
                "description": description_input,
            }
            if posted_input is not None:
                record["posted_at"] = posted_input.isoformat()
            try:
                imported = import_manual_jobs(store, [record])
            except Exception as exc:
                st.session_state["manual_error"] = f"{type(exc).__name__}: {exc}"
            else:
                problems = imported["errors"] + imported["skipped"]
                if problems:
                    st.session_state["manual_error"] = "; ".join(problems)
                elif not imported["imported"]:
                    st.session_state["manual_message"] = "No new job was added (already stored)."
                else:
                    st.session_state["manual_message"] = "Manual job imported and link verified."
            st.rerun()

st.subheader(section)
if not rows and section == "All Jobs":
    st.info("No jobs stored yet. Click Refresh Jobs or run `python3 -m careerpilot.cli` first.")
    st.stop()

min_score = st.sidebar.slider("Minimum match score", 0, 100, 0, disabled=section == "All Jobs" or section in IT_SECTIONS,
                              help="All Jobs is never filtered by the CV score.")
locations = st.sidebar.multiselect(
    "Locations",
    options=sorted({str(row["location"]) for row in rows}),
)
companies = st.sidebar.multiselect(
    "Company", options=sorted({str(row["company"]) for row in rows})
)
portals = st.sidebar.multiselect(
    "Job portal", options=sorted({str(row["source"]) for row in rows})
)
status_filter = st.sidebar.selectbox(
    "Application status",
    options=["all", *TRACKING_STAGES, "not started", "draft", "ready_for_review", "approved", "submitted", "rejected", "withdrawn"],
)
priority_only = st.sidebar.checkbox(
    f"Priority jobs only (last {PRIORITY_AGE_DAYS} days)", value=False,
)
available_experience = sorted(
    {row["experience_category"] for row in rows} & set(EXPERIENCE_CATEGORIES),
    key=EXPERIENCE_CATEGORIES.index,
)
experience_filter = st.sidebar.multiselect("Experience requirement", options=available_experience)
experience_levels = st.sidebar.multiselect("Experience level", options=sorted({row["experience_level"] for row in rows}))
posting_windows = {f"Last {limit} days": limit for limit in POSTING_WINDOWS}
posting_date = st.sidebar.selectbox("Posting date", ["Any date", *posting_windows, "Unknown date"])


def _options(field: str, missing: str = "Not specified") -> list[str]:
    return sorted({row[field] or missing for row in rows}, key=str.casefold)


eligibility_filter = st.sidebar.multiselect("Eligibility", options=["A", "B", "C", "D", "Unclassified"])
verification_filter = st.sidebar.multiselect("Verification status", options=_options("verification_status"))
employment_filter = st.sidebar.multiselect("Employment type", options=_options("employment_type"))
category_filter = st.sidebar.multiselect("Job category", options=_options("category"))
if section == "Job Categories":
    category_counts = pd.Series([row["category"] or "Not specified" for row in rows if row["is_it_job"]], dtype="object").value_counts()
    st.dataframe(category_counts.rename_axis("Category").reset_index(name="Vacancies"), hide_index=True)
search = st.sidebar.text_input("Search title, company, or skill")

filtered = []
stages = {}
for row in (all_rows if section in {"Saved Jobs", "Application History"} else rows):
    if section in IT_SECTIONS and not row["is_it_job"]:
        continue
    experience_level = row.get("experience_level", "Experience unspecified")
    if experience_levels and experience_level not in experience_levels:
        continue
    if section == "Fresh Graduate Jobs" and experience_level not in {"Fresh graduate", "Internships"}:
        continue
    if section == "Entry-Level Jobs" and experience_level not in {"Entry level", "0–1 year experience"}:
        continue
    if section == "Recent Jobs" and 15 not in row["posting_windows"]:
        continue
    if section == "Unknown Posting Dates" and row["days_since_posting"] is not None:
        continue
    if section in ROLE_SECTIONS and row["category"] not in ROLE_SECTIONS[section]:
        continue
    if section == "Generative AI" and row["category"] != "Generative AI" and not GENAI_TITLE.search(row["title"]):
        continue
    if section in EXPERIENCE_SECTIONS and row["experience_category"] not in EXPERIENCE_SECTIONS[section]:
        continue
    if section in ELIGIBILITY_SECTIONS and row["eligibility"] != ELIGIBILITY_SECTIONS[section]:
        continue
    if section == "Latest Jobs" and 7 not in row["posting_windows"]:
        continue
    if section == "Recommended Jobs" and not row["scored"]:
        continue
    if section == "Priority Jobs" and not row["priority_recent"]:
        continue
    if section == "High-match Jobs" and (not row["scored"] or row["match_score"] < HIGH_MATCH_MIN):
        continue
    if section == "Saved Jobs" and not row["saved"]:
        continue
    if section == "Application History" and not row["application_status"]:
        continue
    if section != "All Jobs" and section not in IT_SECTIONS and min_score and (not row["scored"] or row["match_score"] < min_score):
        continue
    if locations and row["location"] not in locations:
        continue
    if companies and row["company"] not in companies:
        continue
    if portals and row["source"] not in portals:
        continue

    if priority_only and not row["priority_recent"]:
        continue
    if experience_filter and row["experience_category"] not in experience_filter:
        continue
    if posting_date in posting_windows and posting_windows[posting_date] not in row["posting_windows"]:
        continue
    if posting_date == "Unknown date" and row["days_since_posting"] is not None:
        continue
    if eligibility_filter and (row["eligibility"] or "Unclassified") not in eligibility_filter:
        continue
    if verification_filter and row["verification_status"] not in verification_filter:
        continue
    if employment_filter and (row["employment_type"] or "Not specified") not in employment_filter:
        continue
    if category_filter and (row["category"] or "Not specified") not in category_filter:
        continue
    if search:
        haystack = " ".join([
            row["title"], row["company"], *row["required_skills"], *row["matches"], *row["gaps"],
        ]).casefold()
        if search.casefold() not in haystack:
            continue
    stage = store.tracking_stage(row["id"])
    if status_filter not in {"all", stage, row["application_status"] or "not started"}:
        continue
    stages[row["id"]] = stage
    filtered.append(row)

if section in {"All Jobs", "Recommended Jobs"}:
    filtered.sort(key=lambda row: row["match_score"] if row["scored"] else -1, reverse=True)
elif section in IT_SECTIONS:
    early = {"Internships", "Fresh graduate", "Entry level", "0–1 year experience"}
    filtered.sort(key=lambda row: (row.get("experience_level") not in early, not row["priority_recent"],
                                   row["days_since_posting"] if row["days_since_posting"] is not None else float("inf")))

st.metric("Showing", len(filtered))
if not filtered:
    st.info("No jobs match this section and its current filters.")
    st.stop()

table = pd.DataFrame([
    {
        "Score": row["match_score"],
        "CV analysis": "Analysed" if row["scored"] else "Not Analysed",
        "Title": row["title"],
        "Company": row["company"],
        "Portal": row["source"],
        "Location": row["location"],
        "Category": row["category"] or "Not specified",
        "Eligibility": row["eligibility"] or "Unclassified",
        "Employment type": row["employment_type"] or "Not specified",
        "Verification": row["verification_status"],
        "Last verified (UTC)": row["last_verified_at"] or None,
        "Required experience": row["experience_requirement"],
        "Experience level": row.get("experience_level", "Experience unspecified"),
        "Days since posting": row["days_since_posting"],
        "Posted": row["posted_at"],
        "Priority": "yes" if row["priority_recent"] else "no",
        "Status": stages[row["id"]],
        "Apply": _web_link(row["application_url"]),
    }
    for row in filtered
])
st.dataframe(
    table,
    width="stretch",
    hide_index=True,
    column_config={
        "Apply": st.column_config.LinkColumn("Apply", display_text="Open application", validate=None),
        "Score": st.column_config.NumberColumn("Score", format="%d"),
        "Days since posting": st.column_config.NumberColumn("Days since posting", format="%d"),
    },
)

st.subheader("Job details")
for row in filtered:
    score = f"{row['match_score']}/100" if row["scored"] else "Not Analysed"
    label = f"{score} — {row['title']} at {row['company']} ({row['location']})"
    with st.expander(label, expanded=False):
        if not DEMO and section != "Application History" and st.button(
            "Remove from saved jobs" if row["saved"] else "Save job", key=f"save-job-{row['id']}",
        ):
            store.set_job_saved(row["id"], not row["saved"])
            st.rerun()
        detail_col1, detail_col2 = st.columns(2)
        for link_label, key in [("Open application", "application_url"), ("Open job page", "job_url")]:
            if url := _web_link(row[key]):
                detail_col1.link_button(link_label, url)
        detail_col1.text(f"Source: {row['source']}")
        detail_col1.text(f"Verification: {row['verification_status']}")
        detail_col1.text(f"Status: {stages[row['id']]}")
        detail_col1.text(f"Approved: {'yes' if row['approved'] else 'no'}")
        detail_col2.text(f"Required experience: {row['experience_requirement']}")
        detail_col2.text(f"Posted: {row['posted_at'] or 'Unknown'}")
        detail_col2.text(f"Salary: {row['salary'] or 'Not specified'}")
        if row["required_skills"]:
            detail_col2.text("Required skills: " + ", ".join(row["required_skills"]))
        if row["summary"]:
            st.text(f"Match summary: {row['summary']}")
        if row["matches"]:
            st.text("Matches: " + ", ".join(row["matches"]))
        if row["gaps"]:
            st.text("Gaps: " + ", ".join(row["gaps"]))
        with st.expander("How this score was calculated", expanded=False):
            criteria = row["score_criteria"] or (
                "No local scoring criteria recorded yet. Use Score Stored Jobs Locally to score "
                "this vacancy with the local model."
            )
            st.text(criteria)
        st.caption("Nothing on this page submits an application.")
