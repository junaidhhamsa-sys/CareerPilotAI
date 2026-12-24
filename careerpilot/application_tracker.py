"""Local tracker metadata, history and explicit recruitment follow-up actions."""
from collections import Counter
from contextlib import nullcontext
import csv
from datetime import date, datetime, timedelta, timezone
from io import StringIO
import json
import re

from .application_queue import ApplicationQueue
from .application_duplicates import duplicate_matches
from .recruitment_tracking import RECRUITMENT_TYPES, SUGGESTED_STATUS
from .storage import TRACKER_STAGES, tracker_state_sql

METHODS = ('Employer website', 'Job portal', 'Email (manual)', 'Recruiter / referral', 'Other (manual)')

_POST_APPLICATION = {'Applied', 'Under Review', 'Interview Scheduled', 'Interview Completed', 'Rejected', 'Offer Received', 'Withdrawn'}
_AUTHORIZED_FOLLOWUP = {'Applied', 'Under Review', 'Interview Scheduled', 'Interview Completed', 'Offer Received'}
_METADATA = {'resume_ref', 'application_date', 'method', 'interview_date', 'followup_date', 'notes'}
_EXPORT = ('job_id', 'company', 'title', 'location', 'category', 'source', 'application_url', 'status', 'resume_version',
           'application_date', 'method', 'interview_date', 'followup_date', 'followup_completed', 'recruiter_communications', 'notes')


def _date(value):
    if value == '':
        return ''
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('Use YYYY-MM-DD for tracker dates')
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError('Enter a valid calendar date') from None


def _today():
    return datetime.now(timezone.utc).date()


def _formula_safe(value):
    if not isinstance(value, str):
        return value
    stripped = value.lstrip(' \t\r\n\ufeff')
    return "'" + stripped if stripped[:1] in ('=', '+', '-', '@') or value[:1] in ('\t', '\r', '\n') else value


def _previous_applications(db, job_id):
    return [dict(row) for row in db.execute('''SELECT j.* FROM jobs j WHERE j.id<>? AND (
        EXISTS(SELECT 1 FROM applications a WHERE a.job_id=j.id AND (a.status='submitted' OR
        a.tracking_stage IN ('Applied','Under Review','Interview Scheduled','Interview Completed','Rejected','Offer Received')))
        OR EXISTS(SELECT 1 FROM application_status_history h WHERE h.job_id=j.id AND h.status='Applied')
        OR EXISTS(SELECT 1 FROM application_reviews r WHERE r.job_id=j.id AND r.status='Submitted — Confirmed')
        OR EXISTS(SELECT 1 FROM application_queue q WHERE q.job_id=j.id AND q.status='Submitted — Confirmed'))''', (job_id,))]


def _matches(db, job_id):
    row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not row:
        raise ValueError('Vacancy not found')
    candidates = _previous_applications(db, job_id)
    return duplicate_matches(dict(row), candidates)


def check_submission_overlap(db, job_id, *, confirmed_distinct=False):
    matches = _matches(db, job_id)
    if any(m['confidence'] == 'definite' for m in matches):
        raise ValueError('A previous application exists for the same vacancy')
    if matches and confirmed_distinct is not True:
        raise ValueError('Review possible duplicates and confirm this is a distinct vacancy')


def _state(db, job_id):
    row = db.execute(f'SELECT {tracker_state_sql("a")} FROM applications a WHERE job_id=?', (job_id,)).fetchone()
    return row[0] if row else 'Not Applied'


def _set_state(db, job_id, status):
    if _state(db, job_id) == status:
        return
    db.execute('''INSERT INTO applications(job_id,tracking_stage) VALUES(?,?)
        ON CONFLICT(job_id) DO UPDATE SET tracking_stage=excluded.tracking_stage,updated_at=CURRENT_TIMESTAMP''', (job_id, status))


def _reference(db, job_id, value):
    if value == '':
        return ''
    m = re.fullmatch(r'(resume|package):([1-9][0-9]{0,17})', value or '') if isinstance(value, str) else None
    if not m:
        raise ValueError('Choose a stored resume or package version')
    kind, identifier = m.groups()
    table = 'resume_versions' if kind == 'resume' else 'application_packages'
    row = db.execute(f'SELECT version FROM {table} WHERE id=? AND job_id=?', (int(identifier), job_id)).fetchone()
    if not row:
        raise ValueError('That document version belongs to a different vacancy or no longer exists')
    return f'{kind.title()} v{row["version"]}'


class ApplicationTracker:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _rows(db, job_id=None):
        fields = ','.join(f"COALESCE(t.{k},'') AS {k}" for k in sorted(_METADATA | {'followup_completed'}))
        where, args = ('', ()) if job_id is None else ('WHERE j.id=?', (job_id,))
        sql = f'''SELECT j.id AS job_id,j.company,j.title,j.location,j.category,j.source,j.application_url,
                  {tracker_state_sql('a')} AS status, {fields},
                  (SELECT count(*) FROM application_recruitment_links c WHERE c.job_id=j.id) AS recruiter_communications,
                  ap.id AS confirmed_package_id,
                  CASE WHEN r.status='Submitted — Confirmed' THEN 1 ELSE 0 END AS phase4c_confirmed
              FROM jobs j LEFT JOIN applications a ON a.job_id=j.id LEFT JOIN application_tracking t ON t.job_id=j.id
              LEFT JOIN application_reviews r ON r.job_id=j.id
              LEFT JOIN application_packages ap ON ap.id=r.package_id AND r.status='Submitted — Confirmed'
                     AND EXISTS (SELECT 1 FROM json_each(r.document_scope) WHERE value='resume')
              {where} ORDER BY j.id'''
        results = []
        for row in db.execute(sql, args):
            result = dict(row)
            if not result['resume_ref'] and result['confirmed_package_id']:
                result['resume_ref'] = f"package:{result['confirmed_package_id']}"
            if not result['method'] and result['phase4c_confirmed']:
                result['method'] = 'Employer website'
            result['resume_version'] = _reference(db, result['job_id'], result['resume_ref'])
            results.append(result)
        return results

    def rows(self):
        with self.store._connection() as db:
            return self._rows(db)

    def get(self, job_id):
        with self.store._connection() as db:
            rows = self._rows(db, job_id)
            return rows[0] if rows else None

    def document_options(self, job_id):
        with self.store._connection() as db:
            options = {'': 'Not recorded'}
            for kind, table in (('resume', 'resume_versions'), ('package', 'application_packages')):
                for row in db.execute(f'SELECT id,version FROM {table} WHERE job_id=? ORDER BY version DESC', (job_id,)):
                    options[f'{kind}:{row["id"]}'] = f'{kind.title()} v{row["version"]}'
            return options

    def duplicates(self, job_id):
        with self.store._connection() as db:
            return _matches(db, job_id)

    def update(self, job_id, *, status=None, confirmed_submission=False, confirmed_distinct=False, **metadata):
        if status is not None and status not in TRACKER_STAGES:
            raise ValueError('Unknown tracker status')
        if set(metadata) - _METADATA:
            raise ValueError('Unknown tracker field')
        for key in ('application_date', 'interview_date', 'followup_date'):
            if key in metadata:
                metadata[key] = _date(metadata[key])
        if metadata.get('application_date') and metadata['application_date'] > _today().isoformat():
            raise ValueError('Application date cannot be in the future')
        if 'method' in metadata and metadata['method'] not in ('', *METHODS):
            raise ValueError('Choose a supported application method')
        if 'notes' in metadata:
            if not isinstance(metadata['notes'], str) or len(metadata['notes']) > 12000:
                raise ValueError('Tracker notes must be at most 12,000 characters')
            metadata['notes'] = metadata['notes'].strip()
        worker_guard = ApplicationQueue(self.store)._exclusive_worker() if status == 'Applied' else nullcontext()
        with worker_guard, self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM jobs WHERE id=?', (job_id,)).fetchone():
                raise ValueError('Vacancy not found')
            previous = _state(db, job_id)
            if status is not None and status not in _POST_APPLICATION and db.execute(
                    "SELECT 1 FROM applications WHERE job_id=? AND status='submitted'", (job_id,)).fetchone():
                raise ValueError('A confirmed legacy submission cannot be moved back to preparation')
            if status == 'Applied' and previous != 'Applied':
                if confirmed_submission is not True:
                    raise ValueError('Confirm you personally submitted the application')
                check_submission_overlap(db, job_id, confirmed_distinct=confirmed_distinct)
            if 'resume_ref' in metadata:
                _reference(db, job_id, metadata['resume_ref'])
            if status is not None:
                _set_state(db, job_id, status)
            if status == 'Applied' and confirmed_submission is True:
                db.execute("UPDATE application_queue SET status='Submitted — Confirmed',updated_at=CURRENT_TIMESTAMP WHERE job_id=?",
                           (job_id,))
            if metadata:
                db.execute('INSERT OR IGNORE INTO application_tracking(job_id) VALUES(?)', (job_id,))
                meta = db.execute('SELECT * FROM application_tracking WHERE job_id=?', (job_id,)).fetchone()
                if 'followup_date' in metadata and metadata['followup_date'] != meta['followup_date']:
                    metadata['followup_completed'] = ''
                changed = {k: v for k, v in metadata.items() if meta[k] != v}
                if changed:
                    assignments = ','.join(f'{k}=?' for k in changed)
                    db.execute(f'UPDATE application_tracking SET {assignments},updated_at=CURRENT_TIMESTAMP WHERE job_id=?',
                               (*changed.values(), job_id))
            return self._rows(db, job_id)[0]

    def history(self, job_id=None, *, limit=250):
        limit = max(1, min(int(limit), 1000))
        with self.store._connection() as db:
            where, args = ('', ()) if job_id is None else ('WHERE h.job_id=?', (job_id,))
            return [dict(row) for row in db.execute(f'''SELECT h.*,j.company,j.title FROM application_status_history h
                JOIN jobs j ON j.id=h.job_id {where} ORDER BY h.id DESC LIMIT ?''', (*args, limit))]

    def correspondence(self, job_id=None):
        where, args = ('', ()) if job_id is None else ('WHERE l.job_id=?', (job_id,))
        with self.store._connection() as db:
            return [dict(row) for row in db.execute(f'''SELECT l.message_key,l.job_id,l.classification,l.status_applied,l.linked_at,
                m.received_at,m.portal FROM application_recruitment_links l JOIN gmail_processed m USING(message_key)
                {where} ORDER BY l.linked_at DESC,l.message_key''', args)]

    def link_recruitment(self, message_key, job_id, *, apply_status=False, confirmed=False):
        if confirmed is not True:
            raise ValueError('Confirm the message classification and matching vacancy manually')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            mail = db.execute('SELECT classification,received_at FROM gmail_processed WHERE message_key=?', (message_key,)).fetchone()
            if not mail or mail['classification'] not in RECRUITMENT_TYPES or not db.execute('SELECT 1 FROM jobs WHERE id=?', (job_id,)).fetchone():
                raise ValueError('Choose a stored recruitment message and vacancy')
            if db.execute('SELECT 1 FROM application_recruitment_links WHERE message_key=?', (message_key,)).fetchone():
                raise ValueError('This recruitment message is already linked')
            target = SUGGESTED_STATUS.get(mail['classification'], '') if apply_status else ''
            if apply_status and not target:
                raise ValueError('This classification has no safe status suggestion; link the message only')
            current = _state(db, job_id)
            if target and target != current:
                earlier = db.execute('''SELECT max(m.received_at) FROM application_recruitment_links l
                    JOIN gmail_processed m USING(message_key) WHERE l.job_id=? AND l.status_applied<>'' ''', (job_id,)).fetchone()[0]
                if earlier and earlier > mail['received_at']:
                    raise ValueError('A newer recruitment update is already recorded; link this message without changing status')
                if current in {'Rejected', 'Offer Received', 'Withdrawn'} or (target == 'Under Review' and current in {'Interview Scheduled', 'Interview Completed'}) or (target == 'Interview Scheduled' and current == 'Interview Completed'):
                    raise ValueError('This suggestion conflicts with the recorded status; link it without changing status or review the tracker manually')
                _set_state(db, job_id, target)
            db.execute('''INSERT INTO application_recruitment_links(message_key,job_id,classification,status_applied)
                VALUES(?,?,?,?)''', (message_key, job_id, mail['classification'], target))
            return target

    def followup_suggestion(self, job_id):
        row = self.get(job_id)
        if not row or row['status'] not in _AUTHORIZED_FOLLOWUP:
            return ''
        if row['interview_date'] and row['status'] in {'Interview Scheduled', 'Interview Completed'}:
            return (date.fromisoformat(row['interview_date']) + timedelta(days=2)).isoformat()
        if row['application_date'] and row['status'] in {'Applied', 'Under Review'}:
            return (date.fromisoformat(row['application_date']) + timedelta(days=7)).isoformat()
        return ''

    def followup_draft(self, job_id):
        row = self.get(job_id)
        if not row:
            raise ValueError('Vacancy not found')
        company, title = (' '.join(row[key].split()) for key in ('company', 'title'))
        topic = 'interview' if row['status'] == 'Interview Completed' else 'application'
        return (f'Subject: Follow-up on {title} {topic}\n\nHello {company} hiring team,\n\n'
                f'I am following up on my {topic} for the {title} position. I remain interested and would appreciate any '
                'update you can share about next steps.\n\nThank you for your time.\n[Your name]\n')

    def followups(self, *, today=None):
        today = (today or _today()).isoformat()
        return sorted(({**r, 'due': r['followup_date'] <= today} for r in self.rows() if r['followup_date']
                       and not r['followup_completed'] and r['status'] in _AUTHORIZED_FOLLOWUP),
                      key=lambda r: (r['followup_date'], r['job_id']))

    def complete_followup(self, job_id, *, completed_on):
        completed_on = _date(completed_on)
        if not completed_on or completed_on > _today().isoformat():
            raise ValueError('Record a valid follow-up completion date on or before today')
        with self.store._connection() as db:
            if not db.execute("UPDATE application_tracking SET followup_completed=?,updated_at=CURRENT_TIMESTAMP WHERE job_id=? AND followup_date<>''",
                              (completed_on, job_id)).rowcount:
                raise ValueError('Schedule the follow-up first')

    def summary(self):
        rows = self.rows()
        states = Counter(row['status'] for row in rows)
        reviews = self.store.job_reviews()
        with self.store._connection() as db:
            def count(sql):
                return db.execute(sql).fetchone()[0]

            return {'total_jobs': len(rows), 'active_vacancies': sum(r['verification'].get('status') == 'Active' for r in reviews.values()),
                    'eligible_jobs': sum(r['eligibility'].get('classification') in {'Highly Eligible', 'Eligible'} for r in reviews.values()),
                    'queued_applications': count("SELECT count(*) FROM application_queue WHERE status NOT IN ('Skipped','Submitted — Confirmed')"),
                    'prepared_resumes': count('SELECT count(*) FROM (SELECT job_id FROM resume_versions UNION SELECT job_id FROM application_packages)'),
                    'approved_packages': count("SELECT count(*) FROM application_packages WHERE status='Approved'"),
                    'submitted_applications': count("""SELECT count(*) FROM (SELECT job_id FROM application_status_history WHERE status='Applied'
                        UNION SELECT job_id FROM applications WHERE status='submitted'
                        UNION SELECT job_id FROM application_queue WHERE status='Submitted — Confirmed'
                        UNION SELECT job_id FROM application_reviews WHERE status='Submitted — Confirmed')"""),
                    'interviews': count("SELECT count(DISTINCT job_id) FROM application_status_history WHERE status IN ('Interview Scheduled','Interview Completed')"),
                    'rejections': count("SELECT count(DISTINCT job_id) FROM application_status_history WHERE status='Rejected'"),
                    'offers': count("SELECT count(DISTINCT job_id) FROM application_status_history WHERE status='Offer Received'"),
                    'pending_followups': len(self.followups()),
                    'status_distribution': dict(states)}

    def export_csv(self, job_ids=None):
        selected = None if job_ids is None else set(job_ids)
        output = StringIO(newline='')
        writer = csv.DictWriter(output, fieldnames=_EXPORT)
        writer.writeheader()
        for row in self.rows():
            if selected is None or row['job_id'] in selected:
                writer.writerow({key: _formula_safe(row[key]) for key in _EXPORT})
        return output.getvalue()

    def automation_history(self):
        """Aggregate existing local run summaries without mail bodies, CV content or raw errors."""
        with self.store._connection() as db:
            events = []
            for row in db.execute('SELECT checked_at,name,status,fetched,verified FROM source_runs ORDER BY id DESC LIMIT 200'):
                events.append(dict(at=row['checked_at'], area='Job discovery', status=row['status'],
                                   summary=f"{row['name']}: {row['fetched']} read, {row['verified']} verified"))
            for row in db.execute('SELECT finished_at,summary_json FROM gmail_sync_runs ORDER BY id DESC LIMIT 50'):
                outcome = json.loads(row['summary_json'])
                events.append(dict(at=row['finished_at'], area='Gmail sync', status=outcome.get('status', 'Unknown'),
                                   summary=f"{outcome.get('examined', 0)} processed, {outcome.get('new_jobs', 0)} new jobs"))
            for table, area in (('application_queue', 'Queue snapshot'), ('application_package_tasks', 'Package task snapshot'), ('application_reviews', 'Browser review snapshot')):
                for row in db.execute(f'SELECT updated_at,job_id,status FROM {table} ORDER BY updated_at DESC LIMIT 100'):
                    events.append(dict(at=row['updated_at'], area=area, status=row['status'], summary=f"Job #{row['job_id']}"))
            for row in db.execute('SELECT linked_at,job_id,classification FROM application_recruitment_links ORDER BY linked_at DESC LIMIT 100'):
                events.append(dict(at=row['linked_at'], area='Recruitment linkage', status=row['classification'], summary=f"Job #{row['job_id']}"))
        for row in self.history(limit=100):
            events.append(dict(at=row['recorded_at'], area='Application status', status=row['status'], summary=f"Job #{row['job_id']}"))
        return sorted(events, key=lambda row: row['at'].replace(' ', 'T'), reverse=True)
