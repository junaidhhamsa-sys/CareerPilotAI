"""Offline, non-merging evidence for potential repeat applications."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from .discovery import _public_url_host, normalize_apply_url


_HOST = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*\Z')
_BAD_URL = re.compile(r'[\x00-\x20\x7f\\]|\s')
_BAD_SEGMENTS = frozenset({
    '.', '..', 'login', 'log-in', 'signin', 'sign-in', 'register', 'captcha', 'challenge',
    'click', 'track', 'redirect', 'out', 'unsubscribe', 'preferences',
})
_LISTINGS = frozenset({
    'apply', 'apply-now', 'career', 'careers', 'home', 'index', 'job', 'jobs', 'job-search',
    'job-listings', 'openings', 'vacancies', 'positions', 'opportunities', 'search', 'all',
    'all-jobs', 'listing', 'listings', 'browse', 'results', 'job-board', 'join-us', 'talent-community',
    'current-openings', 'open-positions', 'about', 'contact', 'support', 'help', 'faq', 'privacy',
})
_JOB_ROUTES = frozenset({'job', 'jobs', 'job-detail', 'vacancy', 'vacancies', 'position', 'positions', 'posting', 'postings'})
_ID_QUERY = frozenset({'jobid', 'job_id', 'gh_jid', 'postingid', 'vacancyid', 'requisitionid'})
_REDIRECT_QUERY = {'url', 'target', 'dest', 'destination', 'redirect', 'redirect_uri', 'return', 'returnurl', 'next'}
_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z')
_NUMBER = re.compile(r'[0-9]{1,25}\Z')
_WORKDAY_ID = re.compile(r'(?:^|_)((?:R|REQ|JR)[_-]?[0-9]{2,24}(?:[-_][0-9]+)?)\Z', re.I)
_PROVIDERS = {'Greenhouse', 'Lever', 'Ashby', 'SmartRecruiters', 'Workday', 'LinkedIn', 'Indeed'}
_EMPLOYER_FIELDS = {
    'employer vacancy': ('employer_vacancy_id', 'vacancy_id'),
    'employer requisition': ('employer_requisition_id', 'requisition_id', 'job_requisition_id'),
}
_UNKNOWN = {'unknown', 'not specified', 'not available', 'not applicable', 'n a', 'na', 'none', 'null', 'tbd'}


def _query(parts):
    return parse_qsl(parts.query, keep_blank_values=True, errors='strict')


def _url_parts(url):
    if not isinstance(url, str) or not url or len(url) > 4096 or _BAD_URL.search(url):
        return None
    try:
        parts = urlsplit(url)
        host = _public_url_host(url)
        if (not host or not _HOST.fullmatch(host) or parts.username is not None
                or parts.password is not None or parts.port not in {None, {'https': 443, 'http': 80}[parts.scheme]}):
            return None
        # Do not fold encoded slashes, dot segments, duplicate internal slashes or double escapes.
        path = unquote(parts.path, errors='strict')
        if (_BAD_URL.search(path) or '%' in path or ';' in path or '//' in parts.path
                or re.search(r'%(?:2f|3f|23)', parts.path, re.I)
                or re.search(r'%(?![0-9a-f]{2})', parts.query, re.I)
                or any(s.casefold().split('.', 1)[0] in _BAD_SEGMENTS or s in {'.', '..'}
                       for s in path.split('/'))
                or any(key.casefold() in _REDIRECT_QUERY or re.search(r'[\x00-\x1f\x7f]', key + value)
                       for key, value in _query(parts))):
            return None
        return parts._replace(netloc=host)
    except (ValueError, UnicodeError):
        return None


def _segments(parts):
    return unquote(parts.path).strip('/').split('/')


def _one_param(parts, name):
    values = [value for key, value in _query(parts) if key.casefold() == name]
    return values[0] if len(values) == 1 else ''


def _portal_id(parts, portal):
    """Return ((ID namespace, account), ID) only for known public vacancy routes."""
    if parts.scheme != 'https':
        return None
    host, path = parts.hostname, _segments(parts)
    if portal in {'LinkedIn', 'Indeed'}:
        from .gmail_sync import safe_vacancy, vacancy_key

        # Gmail's importer also accepts permissive fallbacks. Only direct vacancy
        # paths may turn its IDs into definite identity evidence here.
        if portal == 'LinkedIn' and not re.fullmatch(r'/(?:comm/)?jobs/view/(?:[^/%]+-)?[0-9]{1,25}/?', parts.path):
            return None
        if portal == 'Indeed' and (parts.path not in {'/viewjob', '/rc/clk', '/pagead/clk'}
                                  or not _one_param(parts, 'jk')):
            return None
        clean = safe_vacancy(parts.geturl())
        prefix = portal.casefold() + ':'
        if clean and (key := vacancy_key(clean)).startswith(prefix):
            return (portal, ''), key[len(prefix):]
        return None

    if portal == 'Greenhouse' and host in {
        'boards.greenhouse.io', 'job-boards.greenhouse.io', 'boards.eu.greenhouse.io',
        'job-boards.eu.greenhouse.io', 'boards-api.greenhouse.io', 'boards-api.eu.greenhouse.io',
    }:
        if path in (['embed', 'job_app'], ['embed', 'job_board']):
            board = _one_param(parts, 'for')
            token = _one_param(parts, 'token' if path[-1] == 'job_app' else 'gh_jid')
        elif len(path) == 1 and not host.startswith('boards-api.'):
            board, token = path[0], _one_param(parts, 'gh_jid')
        else:
            if path[:2] == ['v1', 'boards'] and host.startswith('boards-api.'):
                path = path[2:]
            if len(path) == 4 and path[-1] == 'apply':
                path = path[:-1]
            if len(path) != 3 or path[1] != 'jobs':
                return None
            board, _, token = path
        selectors = [value for key, value in _query(parts) if key.casefold() in {'token', 'gh_jid'}]
        if (_TOKEN.fullmatch(board) and _NUMBER.fullmatch(token)
                and len(selectors) <= 1 and all(value == token for value in selectors)):
            region = 'eu:' if '.eu.' in host else ''
            return (portal, region + board.casefold()), token

    if portal in {'Lever', 'Ashby'}:
        hosts = {'Lever': {'jobs.lever.co', 'jobs.eu.lever.co'}, 'Ashby': {'jobs.ashbyhq.com'}}
        ending = 'apply' if portal == 'Lever' else 'application'
        if host in hosts[portal] and (len(path) == 2 or (len(path) == 3 and path[-1] == ending)):
            account, token = path[:2]
            if (_TOKEN.fullmatch(account) and _TOKEN.fullmatch(token)
                    and account.casefold() not in _LISTINGS and token.casefold() not in _LISTINGS | {'application'}):
                region = 'eu:' if '.eu.' in host else ''
                return (portal, region + account.casefold()), token

    if portal == 'SmartRecruiters':
        if host == 'jobs.smartrecruiters.com' and (len(path) == 2 or (len(path) == 3 and path[-1] == 'apply')):
            account, posting = path[:2]
        elif host == 'api.smartrecruiters.com' and len(path) == 5 and path[:2] == ['v1', 'companies'] and path[3] == 'postings':
            account, posting = path[2], path[4]
        else:
            return None
        match = re.fullmatch(r'([0-9]{1,25})(?:-[^/]+)?', posting)
        if _TOKEN.fullmatch(account) and match:
            return (portal, account.casefold()), match[1]

    if portal == 'Workday' and re.fullmatch(r'[a-z0-9-]+\.(?:wd[0-9]+\.)?myworkdayjobs\.com', host):
        if path[0] == 'wday' and len(path) >= 6 and path[:3] == ['wday', 'cxs', host.split('.')[0]]:
            path = path[3:]
        if re.fullmatch(r'[a-z]{2,3}-[A-Z]{2}', path[0]):
            path = path[1:]
        if len(path) >= 4 and path[-1] == 'apply':
            path = path[:-1]
        if len(path) >= 3 and path[1] == 'job' and (match := _WORKDAY_ID.search(path[-1])):
            return (portal, host), match[1].upper()
    return None


def _specific_key(parts):
    segments = _segments(parts)
    folded = [segment.casefold().split('.', 1)[0] for segment in segments]
    query = _query(parts)
    if folded[-1] in {'apply', 'application'} and len(folded) >= 3:
        folded = folded[:-1]
    ids = [value for key, value in query if key.casefold() in _ID_QUERY]
    detail_path = len(folded) >= 2 and folded[-2] in _JOB_ROUTES and folded[-1] and folded[-1] not in _LISTINGS
    detail_query = folded[-1] in _JOB_ROUTES | {'apply', 'careers'} and len(ids) == 1 and _TOKEN.fullmatch(ids[0])
    if not (detail_path or detail_query) or (ids and (len(ids) != 1 or not _TOKEN.fullmatch(ids[0]))):
        return ''
    # Reuse the stored fingerprint's canonicalizer, but retain meaningful unfamiliar params
    # (e.g. referenceId/sourceId) and blanks otherwise dropped by its broad tracking rules.
    canonical = urlsplit(normalize_apply_url(parts.geturl()))
    preserved = [(key, value) for key, value in query if not key.casefold().startswith('utm_')
                 and key.casefold() not in {'fbclid', 'gclid', 'ref', 'referrer', 'source'}]
    if len({key.casefold() for key, _ in preserved}) != len(preserved):
        return ''
    return urlunsplit(canonical._replace(query=urlencode(sorted(preserved))))


def _field(record, key):
    try:
        return record[key]
    except (TypeError, KeyError, IndexError):
        return getattr(record, key, None)


def _url_selector(url):
    """Selectors veto a same-site mismatch; they never replace exact URL equality."""
    parts = urlsplit(url)
    query = _query(parts)
    for name, token in query:
        if name.casefold() in _ID_QUERY:
            scope = (parts.scheme, parts.netloc, parts.path, name, tuple(pair for pair in query if pair[0] != name))
            return ('URL selector', scope), token
    return None


def _text(value):
    if not isinstance(value, str):
        return ''
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _words(value):
    text = ' '.join(re.sub(r'[\W_]+', ' ', _text(value)).split())
    return text if text not in _UNKNOWN else ''


def _metadata(record):
    return tuple(_words(_field(record, field)) for field in ('company', 'title', 'location'))


def _explicit_id(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and _TOKEN.fullmatch(value) and _words(value) and value != '0':
        return value
    return ''


def _evidence(record):
    # Gmail's module imports storage; defer it so storage can safely import this assessor.
    from .gmail_sync import portal_for

    ids, urls = defaultdict(set), set()
    for field in ('application_url', 'job_url'):
        parts = _url_parts(_field(record, field))
        if not parts:
            continue
        portal = portal_for(parts.hostname)
        if portal in _PROVIDERS:
            if identity := _portal_id(parts, portal):
                namespace, token = identity
                ids[namespace].add(token)
        elif key := _specific_key(parts):
            urls.add(key)
            if selector := _url_selector(key):
                namespace, token = selector
                ids[namespace].add(token)
    employer = _text(_field(record, 'company')) if _words(_field(record, 'company')) else ''
    stable_employer = _explicit_id(_field(record, 'employer_id'))
    scope = ('employer_id', stable_employer) if stable_employer else ('company', employer) if employer else None
    if scope:
        for kind, fields in _EMPLOYER_FIELDS.items():
            for field in fields:
                if token := _explicit_id(_field(record, field)):
                    ids[(kind, scope)].add(token)
    return ids, urls, scope


def _shared_ids(ids, other_ids, scope, other_scope):
    for namespace in ids.keys() & other_ids.keys():
        yield namespace, ids[namespace], other_ids[namespace]
    # Workday requisitions are tenant-scoped. Bridge to a literal employer requisition
    # only within the same employer scope, not directly between different Workday tenants.
    if scope and scope == other_scope:
        namespace = ('employer requisition', scope)
        for explicit, derived in ((ids, other_ids), (other_ids, ids)):
            if namespace not in explicit:
                continue
            workday = set().union(*(tokens for (provider, _), tokens in derived.items() if provider == 'Workday'))
            if workday:
                yield namespace, explicit[namespace], workday


def duplicate_matches(job, candidates):
    """Return ``{'job_id', 'confidence', 'reason'}`` dictionaries in input order.

    Records may be mappings/SQLite rows or objects with corresponding attributes.
    ``id`` is the local job ID, never evidence. Employer IDs can be provided as
    ``employer_vacancy_id``/``vacancy_id`` or ``employer_requisition_id``/
    ``requisition_id``/``job_requisition_id``. These must be literal employer-
    issued IDs; scope is a stable ``employer_id`` if provided, otherwise the
    company name. ``source`` labels don't establish authority. Caller chooses
    which candidates were submitted; this function does not access the network
    or read or write storage or application state.
    """
    ids, urls, scope = _evidence(job)
    job_id = _field(job, 'id')
    metadata = _metadata(job)
    result = []
    for candidate in candidates:
        candidate_id = _field(candidate, 'id')
        if candidate_id is None or candidate_id == job_id:
            continue
        other_ids, other_urls, other_scope = _evidence(candidate)
        shared = list(_shared_ids(ids, other_ids, scope, other_scope))
        if any(left.isdisjoint(right) for _, left, right in shared):
            continue
        reason = ''
        confidence = 'definite'
        ambiguous = (any(len(tokens) > 1 for tokens in (*ids.values(), *other_ids.values()))
                     or any(len(left) > 1 or len(right) > 1 for _, left, right in shared))
        if not ambiguous:
            if any(kind in _EMPLOYER_FIELDS for (kind, _), _, _ in shared):
                reason = 'Same employer vacancy or requisition ID.'
            elif any(kind != 'URL selector' for (kind, _), _, _ in shared):
                reason = 'Same portal vacancy ID.'
            elif urls & other_urls:
                reason = 'Same specific vacancy URL.'
        if not reason and all(metadata) and metadata == _metadata(candidate):
            confidence, reason = 'possible', 'Same company, normalized title and location; verify manually.'
        if reason:
            result.append({'job_id': candidate_id, 'confidence': confidence, 'reason': reason})
    return result
