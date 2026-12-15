"""Privacy-minimised correlation and telemetry helpers; no external services."""
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from sqlalchemy import select
from .db import Counter, RequestLog, Attempt
from .abuse import safe_abuse_scope

# Uvicorn's configured error logger makes these INFO records visible under
# the existing start.py command. No global logger configuration is changed.
log = logging.getLogger('uvicorn.error.gateway.telemetry')
SCOPES = frozenset({'application_quota', 'application_rpm',
    'application_daily_tokens', 'application_monthly_tokens', 'provider_rpm',
    'provider_daily_tokens', 'provider_daily_requests'})
OUTCOMES = frozenset({'success','provider_unavailable','provider_rejected',
    'quota_rejected','database_unavailable','cancelled','internal_error','stream_failed'})


def quota_scope(value):
    return value if isinstance(value, str) and value in SCOPES else None


class RequestTelemetry:
    """Pure ASGI middleware: observe response completion, not merely headers.

    Generate IDs locally, ignore caller-supplied IDs. Never read a body, query
    string, header value, remote address, exception text or raw path into logs.
    Transport completion does not imply successful model inference.
    """
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        state = scope.setdefault('state', {})
        rid = uuid.uuid4().hex
        state['gateway_request_id'] = rid
        start = time.perf_counter()
        status = None
        complete = False
        disconnected = False
        async def observed_receive():
            nonlocal disconnected
            message = await receive()
            if message['type'] == 'http.disconnect':
                disconnected = True
            return message
        async def observed_send(message):
            nonlocal status, complete
            if message['type'] == 'http.response.start':
                status = message['status']
                headers = [(k, v) for k, v in message.get('headers', []) if k.lower() != b'x-request-id']
                message = {**message, 'headers': headers + [(b'x-request-id', rid.encode('ascii'))]}
            await send(message)
            if message['type'] == 'http.response.body' and not message.get('more_body', False):
                complete = True
        try:
            await self.app(scope, observed_receive, observed_send)
        finally:
            # Route template comes from the application router, not the URL.
            route = getattr(scope.get('route'), 'path', None)
            category = {'/v1/chat/completions':'chat','/v1/optimisation':'optimisation',
                        '/health':'health','/ready':'ready','/metrics':'metrics',
                        '/v1/reports':'reports','/v1/reports/settings':'reports','/v1/reports/generate':'reports','/v1/reports/{report_id}':'reports','/v1/notifications':'notifications','/v1/notifications/settings':'notifications','/v1/notifications/{notification_id}/read':'notifications','/v1/recommendations':'recommendations','/v1/analytics/usage':'analytics','/v1/telemetry':'telemetry','/v1/telemetry/{request_id}':'telemetry'}.get(route,'other')
            outcome = state.get('gateway_outcome')
            if outcome not in OUTCOMES:
                outcome = None
            event = {'event':'gateway_http_request','request_id':rid,'route':category,
                     'app_id':state.get('gateway_app_id'),'http_status':status,
                     'transport_complete':complete,'disconnect_observed':disconnected,
                     'duration_ms':round((time.perf_counter()-start)*1000,2),
                     'inference_outcome':outcome,'quota_scope':quota_scope(state.get('gateway_quota_scope')),
                     'abuse_scope':safe_abuse_scope(state.get('gateway_abuse_scope'))}
            log.info('%s', json.dumps(event, separators=(',',':'), allow_nan=False))


def quota_snapshot(session, app):
    """Current UTC token counters (not provider usage or a billing balance)."""
    dt = datetime.now(timezone.utc)
    keys = {kind:app.id+':'+kind+':'+dt.strftime(fmt)
            for kind,fmt in [('day','%Y%m%d'),('month','%Y%m')]}
    values = dict(session.execute(select(Counter.id,Counter.value).where(Counter.id.in_(list(keys.values())))).all())
    def window(kind, limit):
        accounted = values.get(keys[kind],0)
        return {'limit':limit,'accounted_tokens':accounted,'remaining_tokens':max(0,limit-accounted)}
    return {'as_of_utc':dt.isoformat(),'window_timezone':'UTC',
            'day':window('day',app.daily_tokens),'month':window('month',app.monthly_tokens),
            'requests_per_minute_limit':app.rpm,
            'note':'Accounted tokens include conservative reservations; not necessarily provider-reported usage.'}
