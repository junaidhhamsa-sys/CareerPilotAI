"""Desktop Google OAuth using a loopback callback, PKCE and the sole Gmail read-only scope."""
from __future__ import annotations

import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import webbrowser

SCOPE = 'https://www.googleapis.com/auth/gmail.readonly'
AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
REVOKE_URL = 'https://oauth2.googleapis.com/revoke'
DEFAULT_HOME = Path.home() / 'Library' / 'Application Support' / 'CareerPilotAI' / 'gmail'


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request_json(url: str, *, form=None, token=None, payload=None, limit=3 * 1024 * 1024):
    """Bounded JSON from a fixed Google host; never log response bodies or follow redirects."""
    parts = urlsplit(url)
    if parts.scheme != 'https' or parts.netloc not in {'gmail.googleapis.com', 'oauth2.googleapis.com'}:
        raise ValueError('Unsupported Google endpoint')
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    data = None if form is None else urlencode(form).encode('ascii')
    if payload is not None:
        if form is not None or url != 'https://gmail.googleapis.com/gmail/v1/users/me/messages/send' or not token:
            raise ValueError('Unsupported Google JSON request')
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload).encode('ascii')
    request = Request(url, headers=headers, data=data)
    try:
        with build_opener(ProxyHandler({}), _NoRedirects()).open(request, timeout=18) as response:
            raw = response.read(limit + 1)
    except HTTPError as exc:
        with exc:
            raise GmailHTTPError(exc.code) from None
    if len(raw) > limit:
        raise ValueError('Google response exceeded the local size limit')
    obj = json.loads(raw) if raw else {}
    if not isinstance(obj, dict):
        raise ValueError('Invalid Google response')
    return obj


class GmailHTTPError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f'Google request failed (HTTP {status})')


class GmailAuth:
    scope = SCOPE
    purpose = 'read-only'
    def __init__(self, home=DEFAULT_HOME):
        self.home = Path(home).expanduser()
        self.token_path = self.home / 'token.json'
        self.client_path = self.home / 'desktop-client.json'

    def _save(self, path, values):
        self.home.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.home.is_symlink() or self.home.stat().st_uid != os.getuid():
            raise PermissionError('Credential directory must be owned by the local user')
        self.home.chmod(0o700)
        fd, tmp = tempfile.mkstemp(dir=self.home, prefix='.oauth-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(values, f)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def _read(self, path):
        if self.home.is_symlink() or self.home.stat().st_uid != os.getuid() or self.home.stat().st_mode & 0o077:
            raise PermissionError('Unsafe credential directory')
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'r', encoding='utf-8') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise PermissionError('Unsafe credential file permissions')
            data = json.loads(f.read(32768))
        if not isinstance(data, dict):
            raise ValueError('Invalid credential file')
        return data

    def _scope(self, data):
        if set(str(data.get('scope', '')).split()) != {self.scope}:
            raise ValueError(f'Authorize only Gmail {self.purpose} access')

    def connected(self):
        try:
            token = self._read(self.token_path)
            self._scope(token)
            return bool(token.get('refresh_token'))
        except (OSError, ValueError):
            return False

    def _client(self):
        return self._read(self.client_path)

    def connect(self, desktop_client=None):
        if desktop_client:
            with Path(desktop_client).expanduser().open(encoding='utf-8') as f:
                document = json.loads(f.read(32768))
            client = document.get('installed', {}) if isinstance(document, dict) else {}
            if not isinstance(client, dict) or not all(isinstance(client.get(k), str) and client[k] for k in ('client_id', 'client_secret')):
                raise ValueError('Download a Desktop app OAuth client JSON')
            self._save(self.client_path, {k: client[k] for k in ('client_id', 'client_secret')})
        client = self._client()
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        received = {}

        class Callback(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(3)
                super().setup()

            def log_message(self, *args):
                pass  # OAuth code must not appear in access logs.
            def do_GET(self):
                parts = urlsplit(self.path)
                params = parse_qs(parts.query)
                valid = (parts.path == '/oauth/callback' and self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'
                         and len(params.get('state', [])) == 1 and secrets.compare_digest(params['state'][0], state))
                if valid:
                    received['code'] = params.get('code', [None])[0] if not params.get('error') else None
                self.send_response(200 if valid else 400)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.end_headers()
                self.wfile.write(b'Return to CareerPilotAI.' if valid else b'Invalid OAuth callback.')

        class LoopbackServer(HTTPServer):
            def handle_error(self, *args):
                pass

        with LoopbackServer(('127.0.0.1', 0), Callback) as server:
            server.timeout = 1
            redirect = f'http://127.0.0.1:{server.server_port}/oauth/callback'
            url = AUTH_URL + '?' + urlencode({'client_id': client['client_id'], 'response_type': 'code',
                'redirect_uri': redirect, 'scope': self.scope, 'state': state, 'code_challenge': challenge,
                'code_challenge_method': 'S256', 'access_type': 'offline', 'prompt': 'consent',
                'include_granted_scopes': 'false'})
            if not webbrowser.open(url):
                raise RuntimeError('Could not open the local browser')
            expires = time.monotonic() + 180
            while not received and time.monotonic() < expires:
                server.handle_request()
        if not received.get('code'):
            raise ValueError('Google authorization was declined or timed out')
        result = request_json(TOKEN_URL, form={**client, 'redirect_uri': redirect, 'code_verifier': verifier,
                             'code': received['code'], 'grant_type': 'authorization_code'})
        self._scope(result)
        if not result.get('refresh_token'):
            raise ValueError(f'Google did not grant offline {self.purpose} access')
        self._save(self.token_path, {'scope': self.scope, 'refresh_token': result['refresh_token']})

    def token(self):
        data = self._read(self.token_path)
        self._scope(data)
        result = request_json(TOKEN_URL, form={**self._client(), 'refresh_token': data['refresh_token'],
                             'grant_type': 'refresh_token'})
        if 'scope' in result:
            self._scope(result)
        token = result.get('access_token')
        if not isinstance(token, str) or not token:
            raise ValueError(f'Google did not return a {self.purpose} access token')
        if result.get('refresh_token') and self.token_path.is_file():
            self._save(self.token_path, {'scope': self.scope, 'refresh_token': result['refresh_token']})
        return token

    def disconnect(self, *, revoke=True, remove_client=False):
        revoked = False
        try:
            if revoke and self.token_path.exists():
                token = self._read(self.token_path)
                request_json(REVOKE_URL, form={'token': token['refresh_token']})
                revoked = True
        except (OSError, ValueError, RuntimeError, KeyError):
            pass
        finally:
            self.token_path.unlink(missing_ok=True)
            if remove_client:
                self.client_path.unlink(missing_ok=True)
        return revoked


def main():
    parser = argparse.ArgumentParser(description='CareerPilotAI Gmail read-only OAuth')
    parser.add_argument('action', choices=('connect', 'disconnect', 'status'))
    parser.add_argument('--client', type=Path, help='Google Desktop OAuth JSON (path only)')
    parser.add_argument('--remove-client', action='store_true')
    args = parser.parse_args()
    auth = GmailAuth()
    try:
        if args.action == 'connect':
            auth.connect(args.client)
            print('Gmail read-only authorization saved locally. No emails read.')
        elif args.action == 'disconnect':
            if auth.disconnect(remove_client=args.remove_client):
                print('Local token removed; Google confirmed revocation.')
            else:
                print('Local token removed or absent. If needed, revoke access in Google Account > Third-party connections.')
        else:
            print('Read-only credentials saved locally.' if auth.connected() else 'Not connected.')
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        raise SystemExit(f'Gmail setup failed ({type(exc).__name__}). Check the setup instructions and Google consent.') from None


if __name__ == '__main__':
    main()
