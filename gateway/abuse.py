"""Bounded per-process HTTP admission and optional shared abuse counters.

No provider calls, token reservations, raw credentials or caller-chosen Redis
keys. Admission spans the ASGI response lifetime, including SSE and cleanup.
"""
import asyncio
import hashlib
import time
from dataclasses import dataclass

from fastapi import HTTPException
from starlette.responses import JSONResponse


SCOPES = frozenset({'inference_capacity', 'management_capacity', 'public_capacity',
                    'probe_capacity', 'client_auth', 'admin_auth',
                    'application_management', 'admin_management', 'abuse_limiter_unavailable'})


def safe_abuse_scope(value):
    return value if isinstance(value, str) and value in SCOPES else None


@dataclass(frozen=True)
class AbusePolicy:
    inference_concurrency: int = 8
    management_concurrency: int = 16
    public_concurrency: int = 8
    probe_concurrency: int = 2
    client_auth_rpm: int = 600
    client_peer_rpm: int = 180
    admin_auth_rpm: int = 180
    admin_peer_rpm: int = 120
    application_management_rpm: int = 60
    admin_management_rpm: int = 120
    max_local_buckets: int = 4096

    def __post_init__(self):
        if any(type(v) is not int or not 1 <= v <= 100000 for v in vars(self).values()):
            raise ValueError('Abuse limits must be positive bounded integers')
        if self.inference_concurrency > 8:
            raise ValueError('Inference capacity cannot exceed 8')


class AbuseError(HTTPException):
    def __init__(self, status, scope, message, retry_after):
        super().__init__(status, message, headers={'Retry-After':str(retry_after)})
        self.abuse_scope = scope


def rate_rejection(scope):
    return AbuseError(429, scope, 'API rate limit exceeded', 60)


class LocalWindows:
    """Bounded fixed-window counters; operations contain no await.

    Never evict a current bucket to admit a new identity. Reject when the
    cardinality cap is reached. Increment a group only if every limit passes.
    """
    def __init__(self, max_buckets=4096):
        self.max_buckets = max_buckets
        self.minute = None
        self.counts = {}

    def take(self, minute, limits):
        if minute != self.minute:
            self.minute = minute
            self.counts.clear()
        if len(self.counts) + sum(k not in self.counts for k in limits) > self.max_buckets:
            return False
        if any(self.counts.get(k, 0) >= limit for k,limit in limits.items()):
            return False
        for key in limits:
            self.counts[key] = self.counts.get(key, 0) + 1
        return True


# The caller supplies only a server-defined scope and a verified application ID.
# Saturate at the limit; set expiry atomically when creating a new bucket.
REDIS_TAKE = """local n=redis.call('GET',KEYS[1]);
if not n then redis.call('SET',KEYS[1],1,'EX',120); return 1 end;
if tonumber(n)>=tonumber(ARGV[1]) then return 0 end;
redis.call('INCR',KEYS[1]); return 1"""


class AbuseLimiter:
    def __init__(self, policy, distributed=False, clock=time.time):
        self.policy, self.distributed, self.clock = policy, distributed, clock
        self.windows = LocalWindows(policy.max_local_buckets)

    def _minute(self):
        return int(self.clock() // 60)

    async def _shared(self, redis, minute, key, limit, scope):
        if not self.distributed:
            return
        try:
            if redis is None:
                raise RuntimeError('Redis missing')
            async with asyncio.timeout(3):
                result = await redis.eval(REDIS_TAKE, 1, f'abuse:v1:{key}:{minute}', limit)
            if type(result) is not int or result not in (0,1):
                raise RuntimeError('Invalid limiter response')
        except Exception:
            raise AbuseError(503, 'abuse_limiter_unavailable', 'API rate limiter unavailable', 5) from None
        if result == 0:
            raise rate_rejection(scope)

    async def authenticate(self, request, kind, redis=None):
        p = self.policy
        if kind == 'admin':
            global_limit, peer_limit = p.admin_auth_rpm, p.admin_peer_rpm
        elif kind == 'client':
            global_limit, peer_limit = p.client_auth_rpm, p.client_peer_rpm
        else:
            raise ValueError('Unknown authentication scope')
        # ASGI server peer only; never parse X-Forwarded-For here. Deployments
        # must configure trusted proxy handling at the server/edge separately.
        peer = request.client.host if request.client else 'unknown'
        peer_hash = hashlib.sha256(peer.encode('utf-8')).hexdigest()
        scope = kind + '_auth'
        key = 'auth:' + kind
        minute = self._minute()
        if not self.windows.take(minute, {key:global_limit, key+':peer:'+peer_hash:peer_limit}):
            raise rate_rejection(scope)
        await self._shared(redis, minute, key, global_limit, scope)

    async def management(self, redis=None, app_id=None):
        if app_id is None:
            key, limit, scope = 'management:admin', self.policy.admin_management_rpm, 'admin_management'
        else:
            key, limit, scope = 'management:app:'+app_id, self.policy.application_management_rpm, 'application_management'
        minute = self._minute()
        if not self.windows.take(minute, {key:limit}):
            raise rate_rejection(scope)
        await self._shared(redis, minute, key, limit, scope)


class AdmissionGate:
    """Independent bounded request classes. No admission queue or leases.

    Counters are per ASGI application/process, not cluster-wide. The slot is
    acquired before body intake or DB work, and retained until downstream
    ASGI execution completes, including SSE cancellation and finalization.
    """
    def __init__(self, app, policy):
        self.app = app
        self.limits = {'inference':policy.inference_concurrency,
                       'management':policy.management_concurrency,
                       'public':policy.public_concurrency,
                       'probe':policy.probe_concurrency}
        self.active = dict.fromkeys(self.limits, 0)

    @staticmethod
    def category(scope):
        path = scope.get('path', '')
        root = scope.get('root_path', '')
        if root and path.startswith(root + '/'):
            path = path[len(root):]
        if path in ('/v1/chat/completions', '/v1/optimisation'):
            return 'inference'
        if path in ('/health','/ready'):
            return 'probe'
        if path == '/metrics' or path == '/admin' or path.startswith('/admin/') or path == '/v1' or path.startswith('/v1/'):
            return 'management'
        return 'public'

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        category = self.category(scope)
        if self.active[category] >= self.limits[category]:
            code = category + '_capacity'
            scope.setdefault('state', {})['gateway_abuse_scope'] = code
            response = JSONResponse({'error':{'message':'API capacity exhausted','type':'gateway_error',
                                               'code':503,'abuse_scope':code}}, status_code=503,
                                    headers={'Retry-After':'2','Cache-Control':'no-store',
                                             'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
                                             'Referrer-Policy':'no-referrer',
                                             'Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'"})
            return await response(scope, receive, send)
        self.active[category] += 1
        try:
            return await self.app(scope, receive, send)
        finally:
            self.active[category] -= 1
