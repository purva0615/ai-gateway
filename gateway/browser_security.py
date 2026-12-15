"""Browser-only origin policy and response protections; no cookies or CORS.

Production is served behind a TLS-terminating proxy. The external Host must
be preserved; forwarded headers are deliberately not used for trust decisions.
This is defense in depth, not a substitute for bearer authentication.
"""
import logging
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

log = logging.getLogger('gateway')


def _origin(value):
    try:
        if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) >= 127 for c in value) or '?' in value or '#' in value:
            return None
        u = urlsplit(value)
        if (u.scheme not in ('http', 'https') or not u.hostname or u.username is not None
                or u.password is not None or u.path or u.query or u.fragment):
            return None
        port = u.port
        if port is not None and not 1 <= port <= 65535:
            return None
        return u.scheme, u.hostname.lower(), port if port is not None else (443 if u.scheme == 'https' else 80)
    except (ValueError, UnicodeError):
        return None


def browser_allowed(scope, production):
    headers = scope.get('headers', [])
    sites = [v.lower() for k, v in headers if k.lower() == b'sec-fetch-site']
    if len(sites) > 1 or any(v not in (b'same-origin', b'none') for v in sites):
        return False
    origins = [v for k, v in headers if k.lower() == b'origin']
    if not origins:
        return True  # non-browser API clients still need bearer authentication
    hosts = [v for k, v in headers if k.lower() == b'host']
    if len(origins) != 1 or len(hosts) != 1:
        return False
    try:
        expected = _origin(('https' if production else scope.get('scheme', 'http')) + '://' + hosts[0].decode('ascii'))
        actual = _origin(origins[0].decode('ascii'))
    except UnicodeError:
        return False
    return expected is not None and actual == expected


class BrowserSecurity:
    """Apply protections even to early admission failures and error responses."""
    def __init__(self, app, production=False):
        self.app, self.production = app, production

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path = scope.get('path', '')
        root = scope.get('root_path', '')
        if root and path.startswith(root + '/'):
            path = path[len(root):]
        protected = (path in ('/admin', '/v1', '/metrics') or path.startswith(('/admin/', '/v1/')))
        started = False

        async def secured_send(message):
            nonlocal started
            if message['type'] == 'http.response.start':
                started = True
                headers = {b'x-content-type-options': b'nosniff', b'x-frame-options': b'DENY',
                           b'referrer-policy': b'no-referrer', b'cross-origin-opener-policy': b'same-origin',
                           b'permissions-policy': b'camera=(), microphone=(), geolocation=(), payment=()'}
                if protected or path in ('/', '/client', '/health', '/ready', '/openapi.json', '/docs', '/redoc', '/docs/oauth2-redirect') or message['status'] >= 400:
                    headers[b'cache-control'] = b'no-store'
                if self.production:
                    headers[b'strict-transport-security'] = b'max-age=31536000'
                existing = message.get('headers', [])
                if not any(k.lower() == b'content-security-policy' for k, v in existing):
                    if self.production or path not in ('/docs', '/redoc', '/docs/oauth2-redirect'):
                        headers[b'content-security-policy'] = b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
                # No credentialed browser access from another origin. Never add CORS.
                message = {**message, 'headers': [(k, v) for k, v in existing
                           if k.lower() not in headers and not k.lower().startswith(b'access-control-allow-')] + list(headers.items())}
            await send(message)

        async def reject(status, detail):
            await JSONResponse({'error': {'message': detail, 'type': 'gateway_error', 'code': status}}, status)(scope, receive, secured_send)

        if protected and not browser_allowed(scope, self.production):
            return await reject(403, 'Cross-origin browser request denied')
        try:
            await self.app(scope, receive, secured_send)
        except Exception as exc:
            # Do not propagate arbitrary exception messages to Uvicorn's traceback
            # or to the client. Cancellation is a BaseException and still propagates.
            # In development retain the original exception for debugging/tests.
            if not self.production:
                raise
            log.warning('Unhandled production HTTP failure (%s)', type(exc).__name__)
            if not started:
                return await reject(500, 'Internal server error')
            # A partially sent stream cannot become a successful response.
            raise RuntimeError('Production response interrupted') from None
