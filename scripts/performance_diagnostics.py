"""Credential-free diagnostic helpers for the bounded cloud probe only."""
import asyncio
from collections import Counter
import threading
import time

HTTP_MESSAGES = {
    'Rate limiter unavailable': 'rate_limiter_unavailable',
    'Database unavailable': 'database_unavailable',
    'No healthy eligible provider': 'provider_unavailable',
    'Request limit exceeded': 'request_limit_exceeded',
}
ERROR_TYPES = frozenset({'TimeoutError', 'ConnectTimeout', 'ReadTimeout', 'WriteTimeout',
    'PoolTimeout', 'ConnectionError', 'AuthenticationError', 'AuthorizationError',
    'ResponseError', 'BusyLoadingError', 'MaxConnectionsError', 'OperationalError',
    'InterfaceError', 'IntegrityError', 'ProgrammingError', 'DataError', 'DatabaseError',
    'CancelledError', 'RuntimeError', 'ValueError', 'ConnectError', 'ReadError', 'WriteError',
    'RemoteProtocolError', 'SSLError', 'OSError'})


def error_category(exc):
    name = type(exc).__name__
    return name if name in ERROR_TYPES else 'other_error'


def response_category(status, body):
    # Never return arbitrary upstream or application text.
    if isinstance(body, dict) and isinstance(body.get('error'), dict):
        message = body['error'].get('message')
        if isinstance(message, str) and message in HTTP_MESSAGES:
            return HTTP_MESSAGES[message]
    return 'unclassified_http_error' if status >= 400 else 'invalid_success_response'


def sql_operation(statement):
    # Only fixed tokens, no SQL text, parameters, identifiers, or literals.
    words = statement.lstrip().split(None, 1)
    word = words[0].upper() if words else ''
    return word if word in {'SELECT','INSERT','UPDATE','DELETE','WITH','PRAGMA','CREATE','DROP'} else 'OTHER'


async def sample_loop_lag(stats, interval=.025):
    """Measure scheduling lateness, not Redis server time. No extra network calls."""
    loop = asyncio.get_running_loop()
    stats.loop_thread = threading.get_ident()
    while True:
        deadline = loop.time() + interval
        await asyncio.sleep(interval)
        stats.observe('event_loop_lag_ms', max(0, (loop.time()-deadline)*1000))


def failure_counts(rows):
    return dict(Counter(r.get('category', 'unclassified_failure') for r in rows if not r['valid']))
