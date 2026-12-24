"""Offline extraction of explicit vacancy fields from user-exported email alerts."""

from __future__ import annotations

import base64
import binascii
import json
import re
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .discovery import _manual_host, _specific_url
from .manual import REQUIRED_FIELDS, parse_alert_text

MAX_EMAIL_BYTES = 4 * 1024 * 1024
MAX_GMAIL_EXPORT_BYTES = 8 * 1024 * 1024
_ID_KEYS = {'jk', 'jobid', 'job_id', 'gh_jid', 'postingid', 'vacancyid', 'requisitionid'}
_ATS = ('greenhouse.io', 'lever.co', 'ashbyhq.com', 'smartrecruiters.com', 'workable.com')


def sanitize_alert_url(url: str) -> str:
    """Keep only known vacancy hosts and public identifiers. Never follow links."""
    try:
        url = url.strip().strip('<>')
        parts = urlsplit(url)
        host = (parts.hostname or '').casefold()
        if (parts.scheme != 'https' or parts.username or parts.password or parts.port not in {None, 443}
                or re.search(r'[\x00-\x20\x7f]', url)
                or not (_manual_host(url) or any(host == d or host.endswith('.' + d) for d in _ATS))):
            return ''
        if re.search(r'/(?:click|track|out|redirect|unsubscribe|preferences)(?:[/.]|$)', parts.path, re.I):
            return ''
        ids = [(key, value) for key, value in parse_qsl(parts.query)
               if key.casefold() in _ID_KEYS and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value)]
        canonical = urlunsplit(('https', host, parts.path, urlencode(ids), ''))
        if not ids and _manual_host(url) and not re.search(r'(?:job|vacanc|position|career|opportunit)', parts.path, re.I):
            return ''
        return canonical if _specific_url(canonical) else ''
    except (TypeError, ValueError):
        return ''


class _AlertHTML(HTMLParser):
    """Read labeled text and direct vacancy anchors without loading resources."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self.hidden = 0
        self.href = ''
        self.anchor: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in {'style', 'script', 'head'}:
            self.hidden += 1
        if self.hidden:
            return
        if tag in {'p', 'br', 'tr', 'li', 'section', 'article'}:
            self.chunks.append('\n')
        if tag == 'a':
            self.href = sanitize_alert_url(dict(attrs).get('href') or '')
            self.anchor = []

    def handle_data(self, data):
        if not self.hidden:
            (self.anchor if self.href else self.chunks).append(data)

    def handle_endtag(self, tag):
        if tag in {'style', 'script', 'head'}:
            self.hidden = max(0, self.hidden - 1)
        if self.hidden:
            return
        if tag == 'a' and self.href:
            label = ' '.join(''.join(self.anchor).split())
            prefix = '' if self.chunks and self.chunks[-1].endswith('\n') else '\n'
            if label and not re.fullmatch(r'(?i)(?:apply(?: now)?|view(?: job)?|see(?: job)?|open|details|learn more)', label):
                self.chunks.append(f'{prefix}Title: {label}')
                prefix = '\n'
            self.chunks.append(f'{prefix}URL: {self.href}\n')
            self.href = ''
            self.anchor = []
        elif tag in {'section', 'article', 'li', 'tr'}:
            self.chunks.append('\n\n')


def parse_eml(payload: bytes) -> list[dict[str, str]]:
    """Return only explicitly identifiable listings, ignoring headers and attachments."""
    if len(payload) > MAX_EMAIL_BYTES:
        raise ValueError('Email export exceeds the 4 MiB limit')
    message = BytesParser(policy=policy.default).parsebytes(payload)
    results: dict[str, dict[str, str]] = {}
    bodies = (message.get_body(preferencelist=(kind,)) for kind in ('plain', 'html'))
    for part in bodies:
        if part is None or part.get_content_disposition() == 'attachment' or part.get_filename():
            continue
        kind = part.get_content_type()
        if kind not in {'text/plain', 'text/html'}:
            continue
        try:
            body = part.get_content()
        except (LookupError, ValueError):
            continue
        if kind == 'text/html':
            parser = _AlertHTML()
            parser.feed(body)
            body = ''.join(parser.chunks)
        for record in parse_alert_text(body):
            link = sanitize_alert_url(record['url'])
            if link and all(record.get(field) for field in REQUIRED_FIELDS):
                # Do not persist message descriptions, quoted threads or other mail content.
                fields = {key: record[key] for key in ('title', 'company', 'location', 'posted_at') if record.get(key)}
                if all(len(value) <= 240 and '\n' not in value for value in fields.values()):
                    results.setdefault(link, {**fields, 'url': link})
    return list(results.values())


def parse_gmail_export(payload: bytes) -> list[dict[str, str]]:
    """Import Gmail messages.get(format=raw) JSON without an account or token."""
    if len(payload) > MAX_GMAIL_EXPORT_BYTES:
        raise ValueError('Gmail export exceeds the 8 MiB limit')
    obj = json.loads(payload)
    messages = obj if isinstance(obj, list) else obj.get('messages', [obj]) if isinstance(obj, dict) else []
    if not isinstance(messages, list) or not messages or len(messages) > 50:
        raise ValueError('Expected 1–50 Gmail raw message objects')
    results: dict[str, dict[str, str]] = {}
    for item in messages:
        raw = item.get('raw') if isinstance(item, dict) else None
        if not isinstance(raw, str) or not re.fullmatch(r'[A-Za-z0-9_-]+=*', raw):
            raise ValueError('Gmail export is missing a valid raw message')
        try:
            message = base64.b64decode(raw + '=' * (-len(raw) % 4), altchars=b'-_', validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError('Gmail raw message is not valid base64url') from exc
        for record in parse_eml(message):
            results.setdefault(record['url'], record)
    return list(results.values())
