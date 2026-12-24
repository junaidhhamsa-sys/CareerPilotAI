"""Loopback-only application dashboard, follow-up workspace and audit views."""
import pandas as pd
import streamlit as st

from .application_tracker import ApplicationTracker, METHODS, _today
from .dashboard import POSTING_WINDOWS
from .storage import TRACKER_STAGES


def _job(row):
    return f"{row['title']} — {row['company']} (#{row['job_id']})"


def _metrics(tracker):
    summary = tracker.summary()
    metrics = (('total_jobs', 'Total stored jobs'), ('active_vacancies', 'Active vacancies (verified)'),
               ('eligible_jobs', 'Eligible jobs (assessed)'), ('queued_applications', 'Queued applications'),
               ('prepared_resumes', 'Jobs with prepared resumes'), ('approved_packages', 'Approved packages'),
               ('submitted_applications', 'Confirmed submissions'), ('interviews', 'Interviews scheduled or completed'),
               ('rejections', 'Rejections'), ('offers', 'Offers'), ('pending_followups', 'Pending follow-ups'))
    for start in range(0, len(metrics), 4):
        group = metrics[start:start + 4]
        for col, (name, label) in zip(st.columns(len(group)), group):
            col.metric(label, summary[name])
    st.caption('Active means explicitly verified in Job Verification. Eligible means assessed as Eligible or Highly Eligible. Counts do not infer a submission from Gmail.')
    return summary


def _filters(rows, jobs, reviews):
    def eligibility(r):
        return reviews.get(r['job_id'], {}).get('eligibility', {}).get('classification') or 'Not assessed'

    filters = (
        ('Tracker company', lambda r: r['company']), ('Tracker category', lambda r: r['category'] or 'Unspecified'),
        ('Tracker location', lambda r: r['location']), ('Tracker source', lambda r: r['source']),
        ('Tracker eligibility', eligibility), ('Tracker experience', lambda r: jobs[r['job_id']]['experience_level']),
        ('Tracker status', lambda r: r['status']),
    )
    with st.expander('Tracker filters', expanded=True):
        selections = []
        for batch in (filters[:4], filters[4:]):
            for col, (label, extract) in zip(st.columns(4), batch):
                options = list(TRACKER_STAGES) if label == 'Tracker status' else sorted({extract(r) for r in rows}, key=str.casefold)
                selections.append(col.multiselect(label, options))
        windows = {f'Last {n} days': n for n in POSTING_WINDOWS}
        posted = st.selectbox('Tracker posting date', ('Any date', *windows, 'Unknown date'))
    return [r for r in rows if all(not selected or fn(r) in selected for (_, fn), selected in zip(filters, selections))
            and (posted != 'Unknown date' or jobs[r['job_id']]['days_since_posting'] is None)
            and (posted not in windows or windows[posted] in jobs[r['job_id']]['posting_windows'])]


def show_tracker(store, rows):
    st.subheader('Application Tracker')
    tracker = ApplicationTracker(store)
    _metrics(tracker)
    jobs = {r['id']: r for r in rows}
    entries = {r['job_id']: r for r in tracker.rows() if r['job_id'] in jobs}
    filtered = _filters(list(entries.values()), jobs, store.job_reviews())
    status_counts = pd.Series([r['status'] for r in filtered], dtype='object').value_counts()
    if not status_counts.empty:
        st.bar_chart(status_counts.rename('Vacancies'))
    fields = ('job_id', 'company', 'title', 'location', 'source', 'application_url', 'status', 'resume_version',
              'application_date', 'method', 'interview_date', 'followup_date', 'recruiter_communications', 'notes')
    if not filtered:
        st.info('No applications match these filters.')
    else:
        st.dataframe(pd.DataFrame([{k: r[k] for k in fields} for r in filtered]), hide_index=True)
        st.download_button('Download filtered tracker CSV', tracker.export_csv([r['job_id'] for r in filtered]),
                           file_name='careerpilot-application-tracker.csv', mime='text/csv')
        _editor(tracker, {r['job_id']: r for r in filtered}, entries)


def _editor(tracker, filtered, all_jobs):
    job_id = st.selectbox('Edit tracked vacancy', filtered, format_func=lambda i: _job(filtered[i]))
    row = filtered[job_id]
    overlap = tracker.duplicates(job_id)
    if overlap:
        st.warning('Potential or confirmed previous application matches. Similar titles alone never merge vacancies.')
        st.dataframe(pd.DataFrame([{'Prior vacancy': _job(all_jobs[m['job_id']]) if m['job_id'] in all_jobs else f"#{m['job_id']}",
                                    'Match': m['confidence'], 'Reason': m['reason']} for m in overlap]), hide_index=True)
    options = tracker.document_options(job_id)
    with st.form(f'tracker_edit_{job_id}'):
        status = st.selectbox('Set tracker status', TRACKER_STAGES, index=TRACKER_STAGES.index(row['status']))
        c1, c2 = st.columns(2)
        ref = c1.selectbox('Resume version used', options, index=list(options).index(row['resume_ref']), format_func=options.__getitem__)
        method = c2.selectbox('Application method', ('', *METHODS), index=('', *METHODS).index(row['method']),
                              format_func=lambda item: item or 'Not recorded')
        left, middle, right = st.columns(3)
        applied = left.text_input('Application date (YYYY-MM-DD)', row['application_date'])
        interview = middle.text_input('Interview date (YYYY-MM-DD)', row['interview_date'])
        followup = right.text_input('Follow-up date (YYYY-MM-DD)', row['followup_date'])
        notes = st.text_area('Tracker notes (local only)', row['notes'], max_chars=12000)
        confirmed = st.checkbox('If marking Applied, I submitted this myself and saw confirmation.')
        distinct = st.checkbox('If warned about a possible duplicate, I verified this is a different vacancy.') if overlap else False
        if st.form_submit_button('Save tracker update'):
            try:
                tracker.update(job_id, status=status, resume_ref=ref, method=method, application_date=applied,
                               interview_date=interview, followup_date=followup, notes=notes,
                               confirmed_submission=confirmed, confirmed_distinct=distinct)
            except ValueError as exc:
                st.warning(str(exc))
            else:
                st.rerun()
    with st.expander('Status history and linked recruitment messages'):
        history = tracker.history(job_id)
        if history:
            st.dataframe(pd.DataFrame(history)[['recorded_at', 'previous_status', 'status', 'origin']], hide_index=True)
        else:
            st.caption('No recorded status changes.')
        links = tracker.correspondence(job_id)
        if links:
            st.dataframe(pd.DataFrame(links)[['received_at', 'classification', 'portal', 'status_applied', 'linked_at']], hide_index=True)


def show_followups(store):
    tracker = ApplicationTracker(store)
    st.subheader('Follow-up Manager')
    pending = tracker.followups()
    c1, c2 = st.columns(2)
    c1.metric('Pending follow-ups', len(pending))
    c2.metric('Due or overdue', sum(item['due'] for item in pending))
    if pending:
        st.dataframe(pd.DataFrame([{'Vacancy': _job(r), 'Status': r['status'], 'Scheduled': r['followup_date'], 'Due': r['due']} for r in pending]), hide_index=True)
    options = {r['job_id']: r for r in tracker.rows() if r['status'] in {'Applied', 'Under Review', 'Interview Scheduled', 'Interview Completed', 'Offer Received'}}
    if not options:
        st.info('There are no applications at a follow-up stage.')
        return
    job_id = st.selectbox('Choose follow-up vacancy', options, format_func=lambda i: _job(options[i]))
    row = options[job_id]
    suggested = tracker.followup_suggestion(job_id)
    st.caption(f"Suggested date: {suggested or 'Not enough date information'}. This is a reminder, not a message schedule.")
    new_date = st.text_input('Set follow-up date (YYYY-MM-DD)', row['followup_date'] or suggested, key=f'followup_new_{job_id}')
    try:
        if st.button('Save follow-up date'):
            tracker.update(job_id, followup_date=new_date)
            st.rerun()
        if st.button('Mark follow-up complete', disabled=not row['followup_date'] or bool(row['followup_completed'])):
            tracker.complete_followup(job_id, completed_on=_today().isoformat())
            st.rerun()
    except ValueError as exc:
        st.warning(str(exc))
    if row['followup_completed']:
        st.caption(f"Completed on {row['followup_completed']} (recorded manually).")
    st.caption('This draft stays local. CareerPilotAI never sends it.')
    draft = st.text_area('Follow-up email draft', tracker.followup_draft(job_id), height=200, key=f'followup_draft_{job_id}_{row["status"]}')
    st.download_button('Download follow-up draft', draft, file_name=f'follow-up-job-{job_id}.txt', mime='text/plain')
