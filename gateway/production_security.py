"""Fail-closed production configuration. No network calls or secret logging.

The model allowlist and free-tier flags are operator policy, not proof of
provider billing state. Verify upstream account limits before deployment.
"""
import json
import math
import os
import re
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url


class ConfigurationError(RuntimeError):
    """Messages must be fixed descriptions or known setting names only."""


APPROVED_MODELS = frozenset({
    ('groq', 'openai/gpt-oss-20b'),
    ('gemini', 'gemini-3.5-flash-lite'),
})
# Portfolio ceilings, not upstream provider rate limits. Changing these
# requires review; an accidental environment value cannot increase them.
PROVIDER_CEILINGS = {
    'groq': {'RPM':5, 'DAILY_REQUEST_LIMIT':20, 'DAILY_TOKEN_LIMIT':20_000},
    'gemini': {'RPM':3, 'DAILY_REQUEST_LIMIT':10, 'DAILY_TOKEN_LIMIT':10_000},
}
EMBEDDING_CEILINGS = {'EMBEDDING_RPM':2, 'EMBEDDING_DAILY_REQUEST_LIMIT':20,
                      'EMBEDDING_DAILY_TOKEN_LIMIT':5_000, 'EMBEDDING_MAX_INPUT_CHARS':4_000}
_ALIAS = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}\Z')
_HOST = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9.-]*\Z')


def environment():
    value = os.getenv('APP_ENV', 'development')
    if value not in ('development', 'production'):
        raise ConfigurationError('APP_ENV must be development or production')
    return value


def flag(name, default='0', required=None):
    value = os.getenv(name, default)
    if value not in ('0', '1') or (required is not None and value != required):
        if required is not None:
            raise ConfigurationError(f'Production requires {name}={required}')
        raise ConfigurationError(f'{name} must be 0 or 1')
    return value == '1'


def explicit_limit(name, ceiling):
    value = os.getenv(name, '')
    if not re.fullmatch(r'[0-9]{1,10}', value) or not 1 <= int(value) <= ceiling:
        raise ConfigurationError(f'Production requires explicit {name} between 1 and {ceiling}')
    return int(value)


def credential(name, minimum=1, maximum=512):
    value = os.getenv(name, '')
    if not minimum <= len(value) <= maximum or any(not 33 <= ord(c) <= 126 for c in value):
        raise ConfigurationError(f'Production requires a valid explicit {name}')
    return value


def database_transport(value):
    """Accept only authenticated, single-host psycopg URLs with verified TLS.

    Restrict query options because libpq accepts host, service and TLS
    overrides in them. The IPv4 resolver may still set hostaddr internally
    while retaining the verified hostname, as in the existing DB code.
    """
    try:
        if not isinstance(value, str) or not value or any(c.isspace() for c in value):
            raise ValueError
        url = make_url(value)
        if (url.drivername not in ('postgres', 'postgresql', 'postgresql+psycopg')
                or not url.host or not _HOST.fullmatch(url.host)
                or not url.username or not url.password or not url.database
                or (url.port is not None and not 1 <= url.port <= 65535)):
            raise ValueError
        q = url.query
        if (set(q) - {'sslmode', 'sslrootcert', 'gssencmode', 'channel_binding'}
                or q.get('sslmode') != 'verify-full'
                or q.get('sslrootcert') not in ('system', 'certifi')
                or q.get('gssencmode') != 'disable'
                or q.get('channel_binding', 'prefer') not in ('prefer', 'require')):
            raise ValueError
        if any(os.getenv(name) for name in ('PGSERVICE', 'PGSERVICEFILE', 'PGHOSTADDR')):
            raise ValueError
    except Exception:
        raise ConfigurationError('Production DATABASE_URL requires authenticated PostgreSQL, sslmode=verify-full, sslrootcert=system or certifi, and gssencmode=disable; no alternate routing options') from None
    return value


def redis_transport(value):
    """Disallow URL options that can override redis-py SSL kwargs."""
    try:
        if not isinstance(value, str) or not value or any(c.isspace() for c in value):
            raise ValueError
        url = urlsplit(value)
        if (url.scheme != 'rediss' or not url.hostname or not _HOST.fullmatch(url.hostname)
                or not url.password or url.path not in ('', '/', '/0')
                or '?' in value or '#' in value
                or (url.port is not None and not 1 <= url.port <= 65535)):
            raise ValueError
    except Exception:
        raise ConfigurationError('Production REDIS_URL requires an authenticated rediss URL without query overrides') from None
    return value


def provider_policy(provider):
    prefix = provider.upper()
    credential(prefix + '_API_KEY')
    flag(prefix + '_FREE_TIER_CONFIRMED', required='1')
    for suffix, ceiling in PROVIDER_CEILINGS[provider].items():
        explicit_limit(prefix + '_' + suffix, ceiling)


def production_catalog(model_type):
    """Validate all entries, including ones the old loader silently skipped."""
    try:
        raw = json.loads(os.getenv('MODELS_JSON', '[]'))
        if not isinstance(raw, list) or not 1 <= len(raw) <= 16:
            raise ValueError
        catalog = {}
        for item in raw:
            if type(item) is not dict:
                raise ValueError
            model = model_type(**item)
            if (type(model.alias) is not str or not _ALIAS.fullmatch(model.alias)
                    or model.alias.lower() == 'auto' or model.alias.lower().startswith('demo-')
                    or model.alias in catalog
                    or type(model.provider) is not str or type(model.model) is not str
                    or (model.provider, model.model) not in APPROVED_MODELS
                    or model.free_confirmed is not True
                    or type(model.context) is not int or not 256 <= model.context <= 2_000_000
                    or model.tier not in ('cheap', 'balanced', 'reasoning')
                    or type(model.tools) is not bool or type(model.json_output) is not bool):
                raise ValueError
            for price in (model.input_price, model.output_price):
                if price is not None and (type(price) not in (int, float) or not math.isfinite(price) or price != 0):
                    raise ValueError
            catalog[model.alias] = model
    except Exception:
        raise ConfigurationError('Production MODELS_JSON must contain only unique approved free model entries with valid types and no positive pricing') from None
    for provider in sorted({m.provider for m in catalog.values()}):
        provider_policy(provider)
    return catalog


def validate_production(model_type, database_url=None):
    """Preflight before connections, migrations or application startup."""
    if environment() != 'production':
        raise ConfigurationError('Production preflight requires APP_ENV=production')
    credential('ADMIN_TOKEN', minimum=32)
    database_transport(database_url if database_url is not None else os.getenv('DATABASE_URL'))
    redis_transport(os.getenv('REDIS_URL'))
    flag('ABUSE_DISTRIBUTED', '1', required='1')
    flag('ENABLE_DEMO', required='0')
    flag('SIMULATE_GROQ_FAILURE', required='0')
    flag('AUTO_CREATE_SCHEMA', required='0')
    for name, default in (('DATABASE_PREFER_IPV4','0'), ('PGVECTOR_ENABLED','0'),
                          ('RECONCILE_APP_TOKENS','1'), ('REPORT_SCHEDULER_ENABLED','1')):
        flag(name, default)
    cache = flag('SEMANTIC_CACHE')
    reuse = flag('SEMANTIC_CACHE_REUSE')
    embedding_free = flag('EMBEDDING_FREE_CONFIRMED')
    if reuse and not cache:
        raise ConfigurationError('SEMANTIC_CACHE_REUSE requires SEMANTIC_CACHE=1')
    if cache and reuse:
        if not embedding_free or os.getenv('EMBEDDING_MODEL') != 'gemini-embedding-001':
            raise ConfigurationError('Production semantic reuse requires the approved embedding model and explicit free-tier confirmation')
        credential('GEMINI_API_KEY')
        flag('GEMINI_FREE_TIER_CONFIRMED', required='1')
        for name, ceiling in EMBEDDING_CEILINGS.items():
            explicit_limit(name, ceiling)
    return production_catalog(model_type)


def production_port():
    value = os.getenv('PORT', '8000')
    if not re.fullmatch(r'[0-9]{1,5}', value) or not 1 <= int(value) <= 65535:
        raise ConfigurationError('Production PORT must be a valid TCP port')
    return str(int(value))
