"""Opt-in Gmail alert sync. Only Google API traffic; no attachment or vacancy requests."""
from __future__ import annotations

import base64
import binascii
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
import hashlib
from html.parser import HTMLParser
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from .alerts import sanitize_alert_url
from .discovery import Job, UAE_LOCATION_RE, _parse_publication_date, assess_job
from .gmail_auth import GmailHTTPError, request_json
from .manual import ALERT_KEY_ALIASES, REQUIRED_FIELDS
from .recruitment_tracking import _HINT_TYPES, _explicit_field_hashes, _hashed_links
from .storage import normalize_apply_url

API = 'https://gmail.googleapis.com/gmail/v1/users/me/'
PORTALS = {'linkedin.com': 'LinkedIn', 'indeed.com': 'Indeed', 'indeed.ae': 'Indeed', 'bayt.com': 'Bayt',
           'naukrigulf.com': 'Naukrigulf', 'gulftalent.com': 'GulfTalent', 'dubizzle.com': 'Dubizzle',
           'foundit.com': 'Foundit', 'founditgulf.com': 'Foundit', 'greenhouse.io': 'Greenhouse',
           'lever.co': 'Lever', 'ashbyhq.com': 'Ashby', 'smartrecruiters.com': 'SmartRecruiters', 'workable.com': 'Workable',
           'myworkdayjobs.com': 'Workday', 'recruitee.com': 'Recruitee', 'teamtailor.com': 'Teamtailor'}
ID = re.compile(r'[0-9A-Za-z_-]{1,128}\Z')
SEARCH_DAYS = (7, 15, 30, 60, 90)
ALERT_SUBJECT = re.compile(r'\b(?:job alerts?|recommended jobs|new jobs|jobs for you|job picks|new vacancies|job matches|job recommendations|matching jobs)\b', re.I)
CATEGORIES = {
    'interview': r'\b(?:interview invitation|interview scheduled|schedule (?:an?|your) interview|invite you (?:to|for) (?:an? )?interview|interview availability)\b',
    'offer': r'\b(?:job offer|offer letter|offer of employment)\b',
    'rejection': r'\b(?:not moving forward|not (?:been )?selected|other candidates|unsuccessful application|application (?:was )?rejected)\b',
    'information_request': r'\b(?:additional information|more information about your application|complete your application|additional documents)\b',
    'acknowledgement': r'\b(?:application received|received your application|thank you for (?:applying|your application)|application confirmation)\b',
    'recruiter': r'\b(?:recruiter|talent acquisition|recruitment team|recruitment agency|career opportunity|job opportunity)\b',
}
SUSPICIOUS = re.compile(r'\b(?:recruitment fee|visa processing fee|pay (?:a |the )?(?:deposit|fee)|gift cards?|send (?:your )?password|one[- ]time (?:password|code)|bank login)\b', re.I)
SEARCH = ('subject:"job alert" subject:"jobs for you" subject:"recommended jobs" subject:"new jobs" '
          'subject:"job match" subject:interview subject:application subject:recruitment subject:recruiter '
          'subject:"job opportunity" subject:"job offer" subject:"offer letter" subject:"additional information" '
          'subject:"new vacancies" subject:"job picks" subject:hiring "talent acquisition" "interview availability" '
          '"received your application" "thank you for applying" "schedule an interview" "not moving forward" '
          '"offer of employment" "job description" "employment opportunity" "recruitment team"')
URL_PATTERN = re.compile(r'https?://[^\s<>\"\']+', re.I)


def portal_for(host):
    host = host.casefold().rstrip('.')
    return next((label for domain, label in PORTALS.items() if host == domain or host.endswith('.' + domain)), '')


def safe_vacancy(url):
    if not url or len(url) > 4096 or re.search(r'[\x00-\x20\x7f\\]', url):
        return ''
    try:
        p = urlsplit(url)
        host = p.hostname or ''
        if p.scheme != 'https' or p.username is not None or p.password is not None or p.port not in {443, None}:
            return ''
        portal = portal_for(host)
        if portal == 'LinkedIn' and (match := re.fullmatch(r'/(?:comm/)?jobs/view/(?:[^/%]+-)?(\d{1,25})/?', p.path)):
            return f'https://www.linkedin.com/jobs/view/{match[1]}/'
        if portal == 'Indeed' and p.path in {'/viewjob', '/rc/clk', '/pagead/clk'}:
            ids = [v for k, v in parse_qsl(p.query) if k == 'jk']
            if len(ids) == 1 and ID.fullmatch(ids[0]):
                return f'https://{host}/viewjob?jk={ids[0]}'
            return ''
    except ValueError:
        return ''
    clean = sanitize_alert_url(url)
    if not clean:
        try:
            if portal in {'Workday', 'Recruitee', 'Teamtailor', 'Foundit', 'Indeed'} and re.search(
                    r'/(?:job|jobs|job-detail|o)/[^/]+', p.path, re.I):
                clean = urlunsplit(('https', host, p.path, '', ''))
        except ValueError:
            return ''
        if not clean:
            return ''
    path = unquote(urlsplit(clean).path)
    if (re.search(r'[\x00-\x20\x7f\\%]', path) or any(p in {'.', '..'} for p in path.split('/'))
            or re.search(r'/(?:click|track|out|redirect|unsubscribe|preferences|login|signin)(?:[/.]|$)', path, re.I)):
        return ''
    return clean


class GmailClient:
    def __init__(self, token):
        self._token = token

    @classmethod
    def authorized(cls, auth):
        """Defer token refresh until sync has started recording its attempt."""
        client = cls(None)
        client._authorize = auth.token
        return client

    def _get(self, endpoint, **params):
        return request_json(API + endpoint + '?' + urlencode(params, doseq=True), token=self._token)

    def account_key(self):
        if self._token is None:
            self._token = self._authorize()
        address = self._get('profile', fields='emailAddress').get('emailAddress')
        if not isinstance(address, str) or '@' not in address:
            raise ValueError('No Gmail account identifier')
        return hashlib.sha256(address.strip().casefold().encode()).hexdigest()

    def messages(self, cutoff):
        terms = SEARCH + ' ' + ' '.join(f'from:{domain}' for domain in PORTALS)
        query = f'after:{int(cutoff.timestamp())} -in:sent -in:drafts {{{terms}}}'
        yield from self._message_ids(query)

    def _message_ids(self, query):
        page = ''
        seen_pages = set()
        while True:
            params = {'q': query, 'fields': 'messages(id),nextPageToken', 'maxResults': 100}
            if page:
                params['pageToken'] = page
            result = self._get('messages', **params)
            for item in result.get('messages', []):
                mid = item.get('id')
                if isinstance(mid, str) and ID.fullmatch(mid):
                    yield mid
            page = result.get('nextPageToken')
            if not page:
                break
            if page in seen_pages:
                raise ValueError('Gmail returned a repeated page token')
            seen_pages.add(page)

    def sent_metadata(self, mid):
        if not isinstance(mid, str) or not ID.fullmatch(mid):
            raise ValueError('Invalid Gmail message ID')
        fields = 'id,threadId,labelIds,internalDate,payload(headers)'
        result = self._get('messages/' + mid, format='metadata',
                           metadataHeaders=('From', 'To', 'Cc', 'Bcc', 'Message-ID', 'Subject'), fields=fields)
        if result.get('id') == mid and 'SENT' in result.get('labelIds', ()) and not result.get('internalDate'):
            # Obtain the provider timestamp without requesting bodies or attachments.
            return self._get('messages/' + mid, format='full', fields=fields)
        return result

    def thread_messages(self, tid):
        if not isinstance(tid, str) or not ID.fullmatch(tid):
            raise ValueError('Invalid Gmail thread ID')
        result = self._get('threads/' + tid, format='minimal', fields='messages(id,labelIds)')
        for item in result.get('messages', []):
            mid = item.get('id')
            if (isinstance(mid, str) and ID.fullmatch(mid)
                    and not set(item.get('labelIds', ())) & {'SENT', 'DRAFT', 'SPAM', 'TRASH'}):
                yield mid

    def response_messages(self, cutoff):
        terms = (SEARCH + ' subject:assessment subject:"coding challenge" subject:"technical test"'
                 ' subject:"delivery status notification" subject:undeliverable subject:"delivery failure"'
                 ' from:mailer-daemon from:postmaster')
        yield from self._message_ids(f'after:{int(cutoff.timestamp())} -in:sent -in:drafts {{{terms}}}')

    def message(self, mid):
        if not isinstance(mid, str) or not ID.fullmatch(mid):
            raise ValueError('Invalid Gmail message ID')
        return self._get('messages/' + mid, format='full', fields='internalDate,payload')

    def response_message(self, mid):
        if not isinstance(mid, str) or not ID.fullmatch(mid):
            raise ValueError('Invalid Gmail message ID')
        return self._get('messages/' + mid, format='full', fields='id,threadId,labelIds,internalDate,payload')


def mime_text(part, depth=0):
    if depth > 12 or part.get('filename'):
        return
    headers = {h['name'].casefold(): h.get('value', '') for h in part.get('headers', []) if 'name' in h}
    if 'attachment' in headers.get('content-disposition', '').casefold():
        return
    kind = part.get('mimeType', '').casefold()
    if kind.startswith('multipart/'):
        for child in part.get('parts', []):
            yield from mime_text(child, depth + 1)
    elif kind in {'text/html', 'text/plain'}:
        data = part.get('body', {}).get('data', '')
        if not isinstance(data, str) or not data or len(data) > 1_400_000:
            return
        try:
            decoded = base64.b64decode(data + '=' * (-len(data) % 4), altchars=b'-_', validate=True)
        except (binascii.Error, ValueError):
            return
        yield kind, decoded.decode('utf-8', errors='replace')


class AlertHTML(HTMLParser):
    BLOCKS = {'div', 'tr', 'p', 'br', 'li', 'article', 'section', 'td', 'h2', 'h3', 'h4'}
    CARDS = {'article', 'tr', 'li', 'section', 'div', 'table', 'td'}
    HIDDEN = {'head', 'style', 'script', 'iframe', 'svg', 'template', 'form'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks = []
        self.cards = []
        self.stack = []
        self.hidden = []
        self.href = None
        self.anchors = []
        self.unsafe = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag in self.CARDS:
            self.stack.append((tag, len(self.chunks), len(self.anchors)))
        if tag in self.BLOCKS:
            self.chunks.append('\n')
        if tag == 'a':
            raw = dict(attrs).get('href') or ''
            self.href = (safe_vacancy(raw), len(self.chunks))
            if raw.startswith(('http:', 'https:', '//')) and not self.href[0]:
                self.unsafe += 1

    def handle_data(self, data):
        if not self.hidden:
            self.chunks.append(' '.join(data.split()) or ' ')

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag == 'a' and self.href:
            link, start = self.href
            label = ' '.join(''.join(self.chunks[start:]).split())
            if link:
                self.anchors.append((link, label))
            self.href = None
        if tag in self.BLOCKS:
            self.chunks.append('\n')
        if self.stack and self.stack[-1][0] == tag:
            _, start, links = self.stack.pop()
            if len(self.cards) < 3000 and 0 < len(self.anchors) - links <= 12 and len(self.chunks) - start <= 120:
                self.cards.append((''.join(self.chunks[start:]), self.anchors[links:]))

    def records(self):
        for text, links in self.cards + [(''.join(self.chunks), self.anchors)]:
            if not links or len({vacancy_key(url) for url, _ in links}) != 1 or len(text) > 12000:
                continue
            url = links[0][0]
            label = next((label for _, label in links if label and not GENERIC_ANCHOR.fullmatch(label)), '')
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            records = list(text_records('\n'.join(lines), fallback=url))
            if len(records) == 1 and all(records[0].get(k) for k in REQUIRED_FIELDS):
                yield records[0]
            elif label and lines and lines[0] == label:
                if record := card_record(label, lines[1:], url):
                    yield record


GENERIC_ANCHOR = re.compile(r'(?:apply|view|see|open|learn more|details)(?:\s+(?:now|job|details|posting|vacancy|this job))?', re.I)
EMPLOYMENT = re.compile(r'(?:full[- ]time|part[- ]time|contract|temporary|internship|permanent|freelance)', re.I)


def text_records(text, *, fallback=''):
    """Parse labeled blocks and allow a standalone URL after vacancy facts."""
    record = {}
    for raw in text.splitlines():
        line = raw.strip()
        label, sep, value = line.partition(':')
        key = ALERT_KEY_ALIASES.get(label.strip().casefold()) if sep and label.casefold() != 'date' else None
        if key == 'title' and record.get('title'):
            yield record
            record = {}
        if key and value.strip():
            record.setdefault(key, value.strip())
        elif URL_PATTERN.fullmatch(line) and record.get('title'):
            record.setdefault('url', line.rstrip('.,;)'))
        elif not line and record.get('url'):
            yield record
            record = {}
    if record:
        if fallback:
            record.setdefault('url', fallback)
        yield record


def card_record(title, lines, url):
    fields = dict(title=title, url=url)
    core = []
    for line in lines:
        key, sep, value = line.partition(':')
        named = ALERT_KEY_ALIASES.get(key.casefold().strip()) if sep and key.casefold() != 'date' else None
        if named in {'company', 'location', 'posted_at', 'description', 'experience', 'employment_type'} and value.strip():
            fields.setdefault(named, value.strip())
        elif EMPLOYMENT.fullmatch(line):
            fields.setdefault('employment_type', line)
        elif not GENERIC_ANCHOR.fullmatch(line) and len(core) < 3:
            core.append(line)
    if 'company' not in fields or 'location' not in fields:
        if len(core) >= 2 and UAE_LOCATION_RE.search(core[1]):
            fields.setdefault('company', core[0])
            fields.setdefault('location', core[1])
        elif core and (parts := re.split(r'\s+[·•|]\s+', core[0], maxsplit=1)) and len(parts) == 2 and UAE_LOCATION_RE.search(parts[1]):
            fields.setdefault('company', parts[0])
            fields.setdefault('location', parts[1])
    return fields if all(fields.get(k) for k in REQUIRED_FIELDS) else None


def parse_message(data):
    received = datetime.fromtimestamp(int(data['internalDate']) / 1000, timezone.utc)
    payload = data.get('payload', {})
    headers = {h['name'].casefold(): h.get('value', '') for h in payload.get('headers', []) if 'name' in h}
    sender = parseaddr(headers.get('from', ''))[1].rpartition('@')[2]
    portal = portal_for(sender) or 'Employer / agency / other'
    jobs = {}
    bodies = []
    unsafe = 0
    links = set()
    field_hashes = set()
    for kind, text in mime_text(payload):
        if kind == 'text/html':
            parser = AlertHTML()
            parser.feed(text)
            bodies.append(' '.join(parser.chunks))
            field_hashes.update(_explicit_field_hashes(''.join(parser.chunks), html=True))
            unsafe += parser.unsafe
            links.update(url for url, _ in parser.anchors)
            candidates = parser.records()
        else:
            bodies.append(text)
            field_hashes.update(_explicit_field_hashes(text))
            for url in URL_PATTERN.findall(text):
                if clean := safe_vacancy(url.rstrip('.,;)')):
                    links.add(clean)
                else:
                    unsafe += 1
            candidates = text_records(text)
        for record in candidates:
            if not all(record.get(k) for k in REQUIRED_FIELDS):
                continue
            if url := safe_vacancy(record['url']):
                jobs.setdefault(url, {**record, 'url': url})
    subject = headers.get('subject', '')[:1000]
    signal = subject + '\n' + '\n'.join(bodies)[:16000]
    explicit = next((kind for kind, pattern in CATEGORIES.items() if re.search(pattern, subject, re.I)), '')
    if SUSPICIOUS.search(signal):
        classification, jobs = 'suspicious', {}
    elif explicit and explicit != 'recruiter':
        classification, jobs = explicit, {}
    elif ALERT_SUBJECT.search(subject):
        classification = 'job_alert'
    elif explicit == 'recruiter' or (jobs and not portal_for(sender) and re.search(CATEGORIES['recruiter'], signal, re.I)):
        classification = 'recruiter'
    elif jobs:
        classification = 'job_alert'
    else:
        classification = next((kind for kind, pattern in CATEGORIES.items() if re.search(pattern, signal, re.I)), 'ignored')
    issue = ''
    if not any(b.strip() for b in bodies):
        issue = 'no_supported_inline_body'
    elif classification == 'job_alert' and not jobs:
        issue = 'missing_vacancy_fields_or_unsupported_layout' if links else 'no_supported_vacancy_link'
    hints = {'vacancy_hashes': _hashed_links(links), 'field_hashes': sorted(field_hashes)} if classification in _HINT_TYPES else {}
    return {'received_at': received.isoformat(), 'classification': classification, 'portal': portal,
            'unsafe_links': unsafe, 'jobs': list(jobs.values()),
            'parse_issue': issue, 'recruitment_hints': hints}


def vacancy_key(url):
    try:
        key = normalize_apply_url(safe_vacancy(url) or url)
    except ValueError:
        return ''
    if key:
        p = urlsplit(key)
        portal = portal_for(p.hostname or '')
        if portal == 'LinkedIn' and (match := re.search(r'/jobs/view/(?:[^/]+-)?(\d+)(?:/|$)', p.path)):
            return f'linkedin:{match[1]}'
        if portal == 'Indeed' and (job_id := dict(parse_qsl(p.query)).get('jk')):
            return f'indeed:{job_id}'
        path = p.path.rstrip('/')
        if path.endswith('/apply'):
            path = path[:-6].rstrip('/')
        key = urlunsplit((p.scheme, p.netloc, path, p.query, ''))
    return key


def sync_gmail(store, client, *, now=None, days=30, reprocess=False):
    if type(days) is not int or days not in SEARCH_DAYS:
        raise ValueError('Unsupported Gmail search period')
    started = now or datetime.now(timezone.utc)
    cutoff = started - timedelta(days=days)
    result = dict(status='ok', examined=0, already_seen=0, new_jobs=0, duplicates=0,
                  ignored_jobs=0, unsafe_links=0, errors=0, error_reason='', days=days, reprocess=reprocess,
                  matching_emails=0, search_complete=False, job_alert_emails=0, vacancies_extracted=0,
                  unsupported_formats=0, rejected_reasons={}, parse_reasons={}, recruiter_messages=0, classifications={},
                  outside_window=0, error_counts={}, api_profile_ok=False)
    ids = set()

    def count(group, reason):
        counts = result[group]
        counts[reason] = counts.get(reason, 0) + 1

    def error(exc, stage):
        label = f'{stage}: HTTP {exc.status}' if isinstance(exc, GmailHTTPError) else f'{stage}: {type(exc).__name__}'
        result['errors'] += 1
        result['error_reason'] = label
        count('error_counts', label)

    try:
        account = client.account_key()
        result['api_profile_ok'] = True
        for mid in client.messages(cutoff):
            if mid in ids:
                continue
            ids.add(mid)
            result['matching_emails'] += 1
            key = hashlib.sha256(f'{account}:{mid}'.encode()).hexdigest()
            if not reprocess and store.gmail_seen(key):
                result['already_seen'] += 1
                continue
            try:
                item = parse_message(client.message(mid))
            except (ValueError, TypeError, OverflowError, KeyError, OSError, GmailHTTPError) as exc:
                if isinstance(exc, GmailHTTPError) and exc.status in {401, 403, 429}:
                    raise
                error(exc, 'Message read or parse')
                continue
            if not cutoff <= datetime.fromisoformat(item['received_at']) <= started:
                result['outside_window'] += 1
                continue
            classification = item['classification']
            count('classifications', classification)
            result['job_alert_emails'] += classification == 'job_alert'
            result['recruiter_messages'] += classification in {*CATEGORIES, 'suspicious'}
            if item['parse_issue']:
                result['unsupported_formats'] += 1
                count('parse_reasons', item['parse_issue'])
            result['vacancies_extracted'] += len(item['jobs'])
            candidates = []
            for record in item['jobs']:
                date = record.get('posted_at', '')
                posted = _parse_publication_date(date) if re.match(r'^\d{4}-\d{2}-\d{2}(?:$|T)', date) else None
                job = Job(record['company'][:250], record['title'][:250], record['location'][:250],
                          record['url'], record['url'], record.get('description', '')[:12000],
                          posted if posted and posted <= started else None, 'Email alert',
                          record.get('employment_type', '')[:120])
                experience = record.get('experience', '')[:300]
                checked = replace(job, description=f'Experience: {experience}\n{job.description}' if experience else job.description)
                stats = assess_job(checked, now=started, broad_it=True)
                if not stats['eligible']:
                    result['ignored_jobs'] += 1
                    count('rejected_reasons', stats['reason'])
                    continue
                candidates.append((replace(checked, category=stats['category'], eligibility=stats['eligibility'],
                                           experience=experience or stats['experience'], verification_status='not_checked'),
                                   portal_for(urlsplit(job.application_url).hostname or '') or item['portal']))
            new, duplicates, saved = store.save_gmail_message(key, item, candidates, link_key=vacancy_key, reprocess=reprocess)
            if saved:
                result['examined'] += 1
                result['new_jobs'] += new
                result['duplicates'] += duplicates
                result['unsafe_links'] += item['unsafe_links']
            else:
                result['already_seen'] += 1
        result['search_complete'] = True
    except (ValueError, KeyError, OSError, GmailHTTPError) as exc:
        error(exc, 'Mailbox profile or OAuth' if not result['api_profile_ok'] else 'Mailbox search or read')
    if result['errors']:
        result['status'] = 'partial' if result['examined'] or result['already_seen'] else 'error'
    store.record_gmail_run(started.isoformat(), datetime.now(timezone.utc).isoformat(), result)
    return result
