"""Privacy-preserving, review-only suggestions from processed Gmail metadata."""
from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
import hashlib
import json
import re

from .manual import ALERT_KEY_ALIASES

# Neither email classification nor a vacancy link attests to an application
# outcome. The tracker owns all user-confirmed changes.
SUGGESTED_STATUS = {
    'acknowledgement': 'Under Review',
    'interview': 'Interview Scheduled',
    'rejection': 'Rejected',
    'offer': 'Offer Received',
}
RECRUITMENT_TYPES = frozenset({*SUGGESTED_STATUS, 'recruiter', 'information_request', 'suspicious'})
_HINT_TYPES = RECRUITMENT_TYPES - {'suspicious'}
_HASH = re.compile(r'[0-9a-f]{64}')
_MAX_HINTS = 20
_FIELDS = ('title', 'company', 'location')


def _vacancy_hash(url: str) -> str:
    from .gmail_sync import safe_vacancy, vacancy_key

    clean = safe_vacancy(url)
    key = vacancy_key(clean) if clean else ''
    return hashlib.sha256(f'vacancy:{key}'.encode()).hexdigest() if key else ''


def _hashed_links(links) -> list[str]:
    hashes = {digest for url in links if (digest := _vacancy_hash(url))}
    return sorted(hashes) if len(hashes) <= _MAX_HINTS else []


def _fields_hash(fields) -> str:
    values = [' '.join(fields[field].split()).casefold() for field in _FIELDS]
    if not all(0 < len(value) <= 250 for value in values):
        return ''
    return hashlib.sha256(('fields:' + json.dumps(values)).encode()).hexdigest()


def _explicit_field_hashes(text: str, *, html=False) -> set[str]:
    """Accept a contiguous labeled title/company/location block, not prose."""
    fields, hashes = {}, set()
    for line in text[:16_000].splitlines():
        if html and not line.strip():
            continue  # HTML block tags can add multiple line separators.
        label, sep, value = line.partition(':')
        field = ALERT_KEY_ALIASES.get(label.strip().casefold()) if sep else None
        if field not in _FIELDS or field in fields or not value.strip():
            fields.clear()
        if field in _FIELDS and value.strip():
            fields[field] = value
        if len(fields) == len(_FIELDS):
            if digest := _fields_hash(fields):
                hashes.add(digest)
            fields.clear()
    return hashes


def record_recruitment_hints(store, message_key: str, item: dict, *, connection=None) -> None:
    """Upsert only validated hashes for a processed message, or clear stale hints."""
    payload = item.get('recruitment_hints', {})
    hints = {}
    for kind in ('vacancy_hashes', 'field_hashes'):
        values = payload.get(kind, [])
        hashes = sorted({value for value in values if isinstance(value, str) and _HASH.fullmatch(value)})
        if 0 < len(hashes) <= _MAX_HINTS:
            hints[kind] = hashes
    with (store._connection() if connection is None else nullcontext(connection)) as connection:
        if item['classification'] in _HINT_TYPES and hints:
            connection.execute('''
                INSERT INTO recruitment_hints(message_key, hints_json) VALUES (?, ?)
                ON CONFLICT(message_key) DO UPDATE SET hints_json=excluded.hints_json
            ''', (message_key, json.dumps(hints)))
        else:
            connection.execute('DELETE FROM recruitment_hints WHERE message_key=?', (message_key,))


def _match(hints, url_index, fields_index, linked):
    hashes = hints.get('vacancy_hashes')
    if hashes:
        matches = [url_index.get(digest, set()) for digest in hashes]
        ids = sorted(set().union(*matches))
        if len(ids) == 1 and all(matches):
            return ids, 'high', 'A canonical vacancy link matches one stored job.'
        if ids:
            return ids, 'ambiguous', 'Canonical vacancy links do not identify one job; review the candidates.'
        return [], 'none', 'No stored job matches the canonical vacancy links; select the job manually.'
    if len(linked) == 1:
        return linked, 'high', 'One recorded Gmail vacancy link matches.'
    if linked:
        return linked, 'ambiguous', 'Multiple recorded Gmail vacancy links match; select the job manually.'
    if hashes := hints.get('field_hashes'):
        matches = [fields_index.get(digest, set()) for digest in hashes]
        ids = sorted(set().union(*matches))
        if len(ids) == 1 and all(matches):
            return ids, 'medium', 'Exact labeled job title, company and location match one stored job.'
        if ids:
            return ids, 'ambiguous', 'Labeled job details do not identify one job; review the candidates.'
        return [], 'none', 'No stored job matches the labeled job details; select the job manually.'
    return [], 'none', 'No vacancy link is recorded; select the job manually.'


def list_suggestions(store) -> list[dict]:
    """List review-only suggestions, newest first, with stable candidate IDs."""
    classifications = sorted(RECRUITMENT_TYPES)
    placeholders = ','.join('?' for _ in classifications)
    url_index, fields_index = defaultdict(set), defaultdict(set)
    with store._connection() as connection:
        connection.execute('BEGIN')
        rows = connection.execute(f'''
            SELECT m.message_key, m.received_at, m.classification, l.job_id, h.hints_json
            FROM gmail_processed m LEFT JOIN gmail_job_links l USING(message_key)
            LEFT JOIN recruitment_hints h USING(message_key)
            WHERE m.classification IN ({placeholders})
            ORDER BY m.received_at DESC, m.message_key, l.job_id
        ''', classifications).fetchall()
        if any(row['hints_json'] for row in rows):
            for job in connection.execute('SELECT id, job_url, application_url, title, company, location FROM jobs'):
                for url in {job['job_url'], job['application_url']}:
                    if digest := _vacancy_hash(url):
                        url_index[digest].add(job['id'])
                if digest := _fields_hash(job):
                    fields_index[digest].add(job['id'])
    messages = {}
    candidates = defaultdict(list)
    for row in rows:
        key = row['message_key']
        messages[key] = row
        if row['job_id'] is not None:
            candidates[key].append(row['job_id'])
    suggestions = []
    for key, row in messages.items():
        classification = row['classification']
        if classification == 'suspicious':
            ids, confidence, reason = [], 'none', 'Potentially suspicious message; verify independently before linking.'
        else:
            hints = json.loads(row['hints_json'] or '{}')
            ids, confidence, reason = _match(hints, url_index, fields_index, candidates[key])
        suggestions.append({
            'message_key': key, 'received_at': row['received_at'],
            'classification': classification, 'proposed_status': SUGGESTED_STATUS.get(classification, ''),
            'candidate_job_ids': ids, 'confidence': confidence, 'reason': reason,
        })
    return suggestions
