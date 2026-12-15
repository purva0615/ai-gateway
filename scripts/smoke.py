"""Credential-safe, loopback-only demo smoke test; never use a hosted URL."""
import os
import pathlib
import re
import uuid
from urllib.parse import urlsplit

import httpx


class SmokeFailure(RuntimeError):
    """Fixed messages only; never include response text or credentials."""


def loopback_url(value):
    try:
        u = urlsplit(value)
        if (not isinstance(value, str) or any(ord(c) <= 32 or ord(c) >= 127 for c in value)
                or u.scheme not in ('http', 'https') or u.hostname not in ('127.0.0.1', '::1')
                or u.username is not None or u.password is not None or u.path not in ('', '/')
                or '?' in value or '#' in value or not u.port or not 1 <= u.port <= 65535):
            raise ValueError
        # Reconstruct the literal URL to rule out parser differences.
        host = '[::1]' if u.hostname == '::1' else '127.0.0.1'
        return f'{u.scheme}://{host}:{u.port}'
    except (ValueError, TypeError, UnicodeError):
        raise SmokeFailure('GATEWAY_URL must be an explicit loopback HTTP(S) address and port') from None


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{32}', value):
        raise SmokeFailure('Invalid identifier in smoke response')
    return value


def run_smoke(client, token):
    admin = {'Authorization': 'Bearer ' + token}
    key_id = None
    key_headers = None
    primary_failure = None
    cleanup_failure = None
    requests = None
    try:
        r = client.get('/health')
        r.raise_for_status()
        if r.json().get('mode') != 'local-demo':
            raise SmokeFailure('Smoke requires a local demo-enabled Gateway')
        r = client.post('/admin/apps', headers=admin, json={
            'name': 'Smoke-' + uuid.uuid4().hex[:8],
            'policy': ['demo-primary', 'demo-backup'],
        })
        r.raise_for_status()
        app_id = identifier(r.json()['id'])
        r = client.post('/admin/apps/' + app_id + '/keys', headers=admin)
        r.raise_for_status()
        key = r.json()
        key_id = identifier(key['id'])
        secret = key['key']
        if not isinstance(secret, str) or not secret or any(not 33 <= ord(c) <= 126 for c in secret):
            raise SmokeFailure('Invalid key in smoke response')
        key_headers = {'Authorization': 'Bearer ' + secret}
        r = client.post('/v1/chat/completions', headers=key_headers, json={
            'model': 'demo-primary', 'messages': [{'role': 'user', 'content': 'Hello'}],
        })
        r.raise_for_status()
        if r.json().get('demo') is not True or r.json().get('model') != 'demo-primary':
            raise SmokeFailure('Expected demo primary response')
        r = client.post('/v1/chat/completions', headers=key_headers, json={
            'messages': [{'role': 'user', 'content': '[simulate-503]'}],
        })
        r.raise_for_status()
        if r.json().get('model') != 'demo-backup' or r.json().get('demo') is not True:
            raise SmokeFailure('Expected demo fallback')
        r = client.get('/v1/usage', headers=key_headers)
        r.raise_for_status()
        requests = r.json()['requests']
        if type(requests) is not int or requests < 2:
            raise SmokeFailure('Expected at least two persisted requests')
    except Exception as exc:
        # Only our fixed messages or exception class names can reach stdout.
        primary_failure = str(exc) if isinstance(exc, SmokeFailure) else type(exc).__name__
    finally:
        if key_id is not None:
            try:
                client.post('/admin/keys/' + key_id + '/revoke', headers=admin).raise_for_status()
                if key_headers is not None and client.get('/v1/usage', headers=key_headers).status_code != 401:
                    raise SmokeFailure('Revoked key was not rejected')
            except Exception as exc:
                cleanup_failure = str(exc) if isinstance(exc, SmokeFailure) else type(exc).__name__
    if primary_failure or cleanup_failure:
        message = 'Smoke failed: ' + (primary_failure or 'none')
        if cleanup_failure:
            message += '; revocation verification failed: ' + cleanup_failure
        raise SmokeFailure(message) from None
    return requests


def main():
    try:
        # Validate the destination before reading any local credential.
        base = loopback_url(os.getenv('GATEWAY_URL', 'http://127.0.0.1:8000'))
        token = os.getenv('ADMIN_TOKEN') or (pathlib.Path(os.getenv('DATA_DIR', 'data')) / 'admin-token').read_text().strip()
        if not 32 <= len(token) <= 512 or any(not 33 <= ord(c) <= 126 for c in token):
            raise SmokeFailure('Invalid administrator credential')
        with httpx.Client(base_url=base, timeout=30, follow_redirects=False, trust_env=False) as c:
            requests = run_smoke(c, token)
    except Exception as exc:
        print('FAIL: ' + (str(exc) if isinstance(exc, SmokeFailure) else type(exc).__name__))
        return 1
    print('PASS: demo primary, fallback, persisted usage and verified key revocation', requests)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
