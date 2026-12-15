"""Bounded Gateway integration benchmark; demo inference only, never loads provider credentials."""
import argparse
import asyncio
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from unittest.mock import patch
import uuid

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool, QueuePool
from scripts.performance_probe import percentile, summarize, memory
from scripts.performance_diagnostics import (error_category, response_category, sql_operation,
    sample_loop_lag, failure_counts)

MAX_EVALS = 32
KEY_RE = re.compile(r'rpm:([0-9a-f]{32}):[0-9]{12}\Z')
SCHEMA_RE = re.compile(r'gw_perf_[0-9a-f]{32}\Z')


def postgres_url(raw):
    """Require an explicit direct Neon TLS DSN; refuse routing/option overrides."""
    if not raw:
        raise ValueError('Direct database URL required')
    if raw.startswith('postgres://'):
        raw = 'postgresql+psycopg://' + raw[len('postgres://'):]
    if raw.startswith('postgresql://'):
        raw = 'postgresql+psycopg://' + raw[len('postgresql://'):]
    u = make_url(raw)
    host = u.host or ''
    if (u.drivername != 'postgresql+psycopg' or not host.endswith('.neon.tech')
            or '-pooler' in host or not u.database or not u.username or not u.password
            or u.port not in (None, 5432)):
        raise ValueError('Direct Neon PostgreSQL connection required')
    if set(u.query) - {'sslmode', 'channel_binding', 'connect_timeout'}:
        raise ValueError('Unsupported database URL parameters')
    if u.query.get('sslmode') not in {'require', 'verify-ca', 'verify-full'}:
        raise ValueError('TLS required')
    if u.query.get('channel_binding', 'prefer') not in {'prefer', 'require'}:
        raise ValueError('Unsupported channel binding')
    return u.difference_update_query(['connect_timeout'])


def redis_url(raw):
    if not raw:
        raise ValueError('Redis URL required')
    u = urlsplit(raw)
    if (u.scheme != 'rediss' or not (u.hostname or '').endswith('.upstash.io')
            or not u.password or u.path not in ('', '/', '/0') or u.query or u.fragment
            or u.port not in (None, 6379)):
        raise ValueError('TLS Upstash Redis URL required')
    return raw


def read_redis_setting():
    # Read only REDIS_URL, never import .env into the process environment.
    if os.getenv('CLOUD_PERFORMANCE_REDIS_URL'):
        return os.environ['CLOUD_PERFORMANCE_REDIS_URL']
    for line in Path('.env').read_text(encoding='utf-8-sig').splitlines():
        k, sep, v = line.partition('=')
        if sep and k.strip() == 'REDIS_URL':
            return v.strip()
    return None


def distribution(values):
    return {'samples': len(values), 'mean': round(sum(values)/len(values), 2) if values else None,
            **{f'p{p}': percentile(values, p/100) for p in (50, 95, 99)}}


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.active = set()
        self.values = defaultdict(list)
        self.peak = 0
        self.checkouts = 0
        self.counts = defaultdict(int)
        self.loop_thread = None

    def observe(self, name, value):
        with self.lock:
            self.values[name].append(value)

    def add(self, name, start):
        self.observe(name, (time.perf_counter()-start)*1000)

    def count(self, name, category):
        with self.lock:
            self.counts[(name, category)] += 1

    def db_timing(self, name, start):
        elapsed = (time.perf_counter()-start)*1000
        location = "event_loop" if threading.get_ident() == self.loop_thread else "other_thread"
        with self.lock:
            self.values[name].append(elapsed)
            self.values[name+"_"+location].append(elapsed)

    def checkout(self, record):
        with self.lock:
            self.active.add(id(record))
            self.checkouts += 1
            self.peak = max(self.peak, len(self.active))

    def checkin(self, record):
        with self.lock:
            self.active.discard(id(record))

    def reset(self):
        with self.lock:
            if self.active:
                raise RuntimeError('Outstanding checkout at phase boundary')
            self.values.clear()
            self.counts.clear()
            self.peak = self.checkouts = 0

    def snapshot(self):
        with self.lock:
            return {'pool': {'checkouts': self.checkouts, 'peak_active': self.peak,
                             'active_at_end': len(self.active)},
                    **{k: distribution(self.values[k]) for k in (
                        'pool_acquisition_ms', 'transaction_until_end_requested_ms',
                        'sql_cursor_execution_ms', 'driver_commit_ms', 'driver_rollback_ms', 'redis_eval_ms',
                        'event_loop_lag_ms', 'sql_cursor_execution_ms_event_loop',
                        'sql_cursor_execution_ms_other_thread', 'pool_acquisition_ms_event_loop',
                        'pool_acquisition_ms_other_thread', 'driver_commit_ms_event_loop',
                        'driver_commit_ms_other_thread', 'driver_rollback_ms_event_loop',
                        'driver_rollback_ms_other_thread')},
                    'diagnostic_counts': {group: {category: n for (g, category), n in self.counts.items() if g == group}
                        for group in ('redis_errors', 'sql_errors', 'sql_operations')}}


def measured_engine(url, stats, schema=None):
    class TimedPool(QueuePool):
        def connect(self):
            t = time.perf_counter()
            try:
                return super().connect()
            finally:
                stats.db_timing('pool_acquisition_ms', t)

    kwargs = {'poolclass': TimedPool, 'pool_pre_ping': True, 'pool_timeout': 10,
              'hide_parameters': True}
    if schema is not None:
        if not SCHEMA_RE.fullmatch(schema):
            raise ValueError('Invalid temporary schema')
        kwargs.update(pool_size=3, max_overflow=2, connect_args={
            'connect_timeout': 5,
            'options': f'-csearch_path={schema} -clock_timeout=5000 -cstatement_timeout=10000'})
    else:
        kwargs.update(connect_args={'check_same_thread': False, 'timeout': 10})
    eng = create_engine(url, **kwargs)

    # SQLAlchemy's commit/rollback events fire before driver I/O. Time the
    # engine-local dialect methods as separate, overlapping component metrics.
    def timed_driver(method, label):
        def call(*args, **kwargs):
            t = time.perf_counter()
            try:
                return method(*args, **kwargs)
            finally:
                stats.db_timing(label, t)
        return call
    eng.dialect.do_commit = timed_driver(eng.dialect.do_commit, 'driver_commit_ms')
    eng.dialect.do_rollback = timed_driver(eng.dialect.do_rollback, 'driver_rollback_ms')

    @event.listens_for(eng, 'connect')
    def verify(dbapi, record):
        if schema is None:
            dbapi.execute('PRAGMA foreign_keys=ON')
            dbapi.execute('PRAGMA journal_mode=WAL')
        else:
            # Verify every physical connection before it is returned to Gateway.
            # No public fallback. Connection-local setting is retained across transactions.
            try:
                with dbapi.cursor() as cur:
                    cur.execute("SELECT current_schema(), current_setting('search_path')")
                    actual = cur.fetchone()
                if actual != (schema, schema):
                    raise RuntimeError('Schema isolation failed')
            finally:
                dbapi.rollback()

    @event.listens_for(eng, 'checkout')
    def checkout(dbapi, record, proxy):
        stats.checkout(record)

    @event.listens_for(eng, 'checkin')
    def checkin(dbapi, record):
        stats.checkin(record)

    @event.listens_for(eng, 'begin')
    def begin(conn):
        conn.info['gw_perf_begin'] = time.perf_counter()

    def transaction_end(conn):
        start = conn.info.pop('gw_perf_begin', None)
        if start is not None:
            stats.add('transaction_until_end_requested_ms', start)

    event.listen(eng, 'commit', transaction_end)
    event.listen(eng, 'rollback', transaction_end)

    @event.listens_for(eng, 'before_cursor_execute')
    def before(conn, cursor, statement, parameters, context, executemany):
        context.gw_perf_start = time.perf_counter()

    @event.listens_for(eng, 'after_cursor_execute')
    def after(conn, cursor, statement, parameters, context, executemany):
        stats.db_timing('sql_cursor_execution_ms', context.gw_perf_start)
        stats.count('sql_operations', sql_operation(statement))

    @event.listens_for(eng, 'handle_error')
    def db_error(context):
        stats.count('sql_errors', error_category(context.original_exception))

    return eng


class RedisProbe:
    """Time the actual Gateway Lua call, changing only its isolated key namespace."""
    def __init__(self, raw, run_id, stats, tenant_ids):
        self.raw, self.stats, self.tenant_ids = raw, stats, tenant_ids
        self.prefix = 'gwperf:' + run_id + ':'
        self.keys = set()
        self.calls = 0

    async def eval(self, script, numkeys, key):
        match = KEY_RE.fullmatch(key)
        if numkeys != 1 or not match or match[1] not in self.tenant_ids:
            raise RuntimeError('Unexpected Redis key')
        if self.calls >= MAX_EVALS:
            raise RuntimeError('Redis probe call budget exhausted')
        self.calls += 1
        scoped = self.prefix + key
        self.keys.add(scoped)  # track before network I/O, even if response is lost
        t = time.perf_counter()
        try:
            return await self.raw.eval(script, numkeys, scoped)
        except (Exception, asyncio.CancelledError) as exc:
            self.stats.count('redis_errors', error_category(exc))
            raise
        finally:
            self.stats.add('redis_eval_ms', t)

    async def cleanup(self):
        if not self.keys:
            return True
        keys = sorted(self.keys)
        # Exact keys only; no KEYS, SCAN, FLUSHDB, or production-key deletion.
        await asyncio.wait_for(self.raw.delete(*keys), timeout=5)
        return await asyncio.wait_for(self.raw.exists(*keys), timeout=5) == 0


class OfflineRedis:
    """In-memory test double: not Redis, no networking, no TTL timing simulation."""
    def __init__(self):
        self.values = {}

    async def eval(self, script, numkeys, key):
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def delete(self, *keys):
        return sum(self.values.pop(k, None) is not None for k in keys)

    async def exists(self, *keys):
        return sum(k in self.values for k in keys)


def safe_environment(directory):
    os.environ.update({'DATA_DIR': directory, 'DATABASE_URL': 'sqlite:///'+str(Path(directory)/'unused.db'),
        'ADMIN_TOKEN': secrets.token_urlsafe(40), 'APP_ENV': 'development', 'ABUSE_DISTRIBUTED': '0', 'MODELS_JSON': '[]',
        'ENABLE_DEMO': '0', 'AUTO_CREATE_SCHEMA': '0', 'SEMANTIC_CACHE': '0',
        'SEMANTIC_CACHE_REUSE': '0', 'EMBEDDING_FREE_CONFIRMED': '0', 'PGVECTOR_ENABLED': '0',
        'REPORT_SCHEDULER_ENABLED': '0', 'SIMULATE_GROQ_FAILURE': '0', 'RECONCILE_APP_TOKENS': '0',
        'DEMO_RPM': '32', 'DEMO_DAILY_REQUEST_LIMIT': '32', 'DEMO_DAILY_TOKEN_LIMIT': '100000'})
    for key in ('REDIS_URL', 'GROQ_API_KEY', 'GEMINI_API_KEY', 'OPENAI_API_KEY',
                'OLLAMA_API_KEY', 'CONCURRENCY_DATABASE_URL', 'CLOUD_PERFORMANCE_REDIS_URL'):
        os.environ.pop(key, None)


def run(samples, cloud, db=None, redis=None):
    if 'gateway.main' in sys.modules:
        raise RuntimeError('Run in a fresh Python process')
    if not 4 <= samples <= 8:
        raise ValueError('Samples outside safe bounds')
    if cloud:
        db, redis = postgres_url(db), redis_url(redis)
    import httpx
    import uvicorn
    from sqlalchemy.orm import sessionmaker
    run_id = uuid.uuid4().hex
    schema = 'gw_perf_' + run_id if cloud else None
    cleanup = {'schema': schema, 'schema_removed': None, 'redis_exact_keys_removed': None,
               'redis_keys_touched': 0, 'server_stopped': None}
    result = {'schema_version': 2, 'generated_utc': datetime.now(timezone.utc).isoformat(),
              'environment': {'platform': platform.system(), 'python': platform.python_version(),
                  'database': 'direct Neon PostgreSQL temporary schema' if cloud else 'temporary SQLite WAL',
                  'redis': 'Upstash TLS' if cloud else 'in-memory test double (not Redis)',
                  'transport': 'loopback TCP HTTP', 'provider': 'demo', 'artificial_provider_delay_ms': 50,
                  'deployment': False, 'abuse_limiter': 'local only; distributed limiter not measured'},
              'limits': {'measured_requests': samples*3, 'max_inference_requests': samples*3+5,
                         'max_redis_eval_calls': MAX_EVALS, 'max_concurrency': 4},
              'phases': {}, 'checks': {}, 'cleanup': cleanup, 'external_llm_calls': 0, 'passed': False}
    stage = 'setup'
    root = eng = thread = server = sock = None
    schema_created = False
    stats = Metrics()
    tenant_ids = set()
    with tempfile.TemporaryDirectory(prefix='gw-cloud-perf-') as directory:
        try:
            safe_environment(directory)
            from gateway import main as gateway
            from gateway.db import Base
            from gateway.config import Model
            from gateway.providers import Demo
            gateway.app.state.session.kw['bind'].dispose()
            if cloud:
                stage = 'create_isolated_schema'
                root = create_engine(db, poolclass=NullPool, hide_parameters=True,
                                     connect_args={'connect_timeout': 5, 'options': '-clock_timeout=5000 -cstatement_timeout=10000'})
                with root.begin() as conn:
                    conn.exec_driver_sql(f'CREATE SCHEMA {schema}')
                    schema_created = True
                print('Temporary schema: '+schema, file=sys.stderr, flush=True)
            stage = 'isolated_metadata'
            eng = measured_engine(db if cloud else 'sqlite:///'+str(Path(directory)/'probe.db'), stats, schema)
            Base.metadata.create_all(eng)
            session = sessionmaker(eng, expire_on_commit=False)
            class DelayedDemo(Demo):
                async def generate(self, model, payload):
                    await asyncio.sleep(.05)
                    return await super().generate(model, payload)
            with patch.object(gateway, 'connect', return_value=(eng, session)):
                app = gateway.create_app(registry={'demo-primary': Model('demo-primary','demo','demo-primary',free_confirmed=True)},
                                         provider_override={'demo': DelayedDemo()})
            if cloud:
                os.environ['REDIS_URL'] = redis
            original = app.router.lifespan_context
            @asynccontextmanager
            async def measured_lifespan(application):
                async with original(application):
                    raw = application.state.redis
                    if cloud and raw is None:
                        raise RuntimeError('Redis required')
                    probe = RedisProbe(raw if cloud else OfflineRedis(), run_id, stats, tenant_ids)
                    application.state.redis = probe
                    lag_task = asyncio.create_task(sample_loop_lag(stats))
                    try:
                        yield
                    finally:
                        lag_task.cancel()
                        await asyncio.gather(lag_task, return_exceptions=True)
                        cleanup['redis_keys_touched'] = len(probe.keys)
                        cleanup['redis_eval_calls'] = probe.calls
                        try:
                            cleanup['redis_exact_keys_removed'] = await probe.cleanup()
                        except Exception:
                            cleanup['redis_exact_keys_removed'] = False
                        finally:
                            application.state.redis = raw
            app.router.lifespan_context = measured_lifespan
            stage = 'start_loopback_server'
            sock = socket.socket(); sock.bind(('127.0.0.1', 0)); sock.listen(32)
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port,
                log_config=None, access_log=False, timeout_graceful_shutdown=10))
            def serve():
                try:
                    server.run(sockets=[sock])
                except BaseException:
                    pass  # main thread reports only the safe startup/transport stage
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            deadline = time.monotonic()+30
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError('Server startup failed')
                time.sleep(.05)
            admin = {'Authorization':'Bearer '+os.environ['ADMIN_TOKEN']}
            def create(client, name, rpm=32, daily=100000):
                r=client.post('/admin/apps', headers=admin, json={'name':name,'rpm':rpm,
                    'daily_tokens':daily,'monthly_tokens':100000,'policy':['demo-primary'],'cache':False})
                r.raise_for_status(); aid=r.json()['id']; tenant_ids.add(aid)
                r=client.post('/admin/apps/'+aid+'/keys', headers=admin); r.raise_for_status()
                return {'Authorization':'Bearer '+r.json()['key']}
            payload={'model':'demo-primary','messages':[{'role':'user','content':'performance-probe'}],
                     'max_tokens':64,'temperature':0}
            with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False,
                              timeout=45, limits=httpx.Limits(max_connections=4,max_keepalive_connections=4)) as client:
                stage='create_test_apps'
                client.get('/ready').raise_for_status()
                h=create(client,'cloud-performance'); q=create(client,'cloud-quota',daily=1)
                rate=create(client,'cloud-rate',rpm=1)
                def send(_):
                    t=time.perf_counter()
                    try:
                        r=client.post('/v1/chat/completions',headers=h,json=payload)
                        valid=(r.status_code==200 and r.json().get('demo') is True
                               and r.json().get('gateway',{}).get('provider')=='demo')
                        row = {'status':r.status_code,'valid':valid,'ms':(time.perf_counter()-t)*1000}
                        if not valid:
                            try: body = r.json()
                            except ValueError: body = None
                            row['category'] = response_category(r.status_code, body)
                        return row
                    except (httpx.HTTPError, ValueError) as exc:
                        return {'status':'client_error','valid':False,'category':error_category(exc),'ms':(time.perf_counter()-t)*1000}
                stage='warmup'
                for i in range(2):
                    if not send(i)['valid']:
                        raise RuntimeError('Warmup failed')
                for workers in (1,2,4):
                    stage=f'phase_{workers}_workers'
                    stats.reset(); t=time.perf_counter(); cpu=time.process_time()
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        rows=list(pool.map(send,range(samples)))
                    phase={**summarize(rows,time.perf_counter()-t),'concurrency':workers,
                           'process_cpu_seconds':round(time.process_time()-cpu,4),
                           'components':stats.snapshot(), 'failure_categories':failure_counts(rows),
                           'all_response_latency_ms':distribution([r['ms'] for r in rows])}
                    result['phases'][str(workers)]=phase
                    print(f'{workers} workers: {phase["successful"]}/{samples} successful',file=sys.stderr,flush=True)
                    if (phase['invalid_or_failed'] or phase['components']['pool']['active_at_end']
                            or phase['components']['redis_eval_ms']['samples']!=samples):
                        raise RuntimeError('Phase verification failed')
                stage='quota_rejection'
                r=client.post('/v1/chat/completions',headers=q,json=payload)
                result['checks']['daily_quota_rejection']=(r.status_code==429 and r.json().get('error',{}).get('quota_scope')=='application_daily_tokens')
                stage='redis_rate_rejection'
                minute=datetime.now(timezone.utc).strftime('%Y%m%d%H%M')
                r1=client.post('/v1/chat/completions',headers=rate,json=payload)
                r2=client.post('/v1/chat/completions',headers=rate,json=payload)
                same=minute==datetime.now(timezone.utc).strftime('%Y%m%d%H%M')
                result['checks']['redis_fixed_window']=(
                    'inconclusive_minute_boundary' if not same else
                    'passed' if r1.status_code==200 and r1.json().get('demo') is True and r2.status_code==429
                    and r2.json().get('error',{}).get('quota_scope')=='application_rpm' else 'failed')
                result['checks']['redis_rate_statuses']=[r1.status_code,r2.status_code]
                result['peak_process_memory_mib']=memory()
        except Exception as exc:
            result['failure']={'stage':stage,'type':type(exc).__name__}
        finally:
            if server is not None:
                server.should_exit=True
            if thread is not None:
                thread.join(25)
            stopped=thread is None or not thread.is_alive()
            cleanup['server_stopped']=stopped
            if sock is not None:
                sock.close()
            if stopped and eng is not None:
                eng.dispose()
            if schema_created:
                cleanup['schema_removed']=False
                if stopped:
                    try:
                        with root.begin() as conn:
                            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS {schema} CASCADE')
                            if conn.exec_driver_sql('SELECT to_regnamespace(%s) IS NULL', (schema,)).scalar() is not True:
                                raise RuntimeError('Schema cleanup verification failed')
                        cleanup['schema_removed']=True
                    except Exception as exc:
                        cleanup['schema_cleanup_error_type'] = type(exc).__name__
            if root is not None:
                root.dispose()
            os.environ.pop('REDIS_URL',None)
    result['passed']=(not result.get('failure') and len(result['phases'])==3
        and result['checks'].get('daily_quota_rejection') is True
        and result['checks'].get('redis_fixed_window')=='passed'
        and cleanup['server_stopped'] and cleanup['redis_exact_keys_removed'] is True
        and (not cloud or cleanup['schema_removed'] is True))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--cloud',action='store_true'); mode.add_argument('--offline',action='store_true')
    parser.add_argument('--confirm-free',action='store_true',help='Confirm available free-tier database and Redis quota; no paid fallback')
    parser.add_argument('--samples',type=int,default=6)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if not 4<=args.samples<=8:
        parser.error('Use 4..8 samples per phase')
    if args.cloud and not args.confirm_free:
        parser.error('Cloud mode requires --confirm-free after checking both provider dashboards')
    # Driver/ASGI traceback strings can contain credentials. Only safe stages and types are printed.
    logging.disable(logging.CRITICAL)
    try:
        db=os.getenv('CONCURRENCY_DATABASE_URL') if args.cloud else None
        redis=read_redis_setting() if args.cloud else None
        result=run(args.samples,args.cloud,db,redis)
        output=args.output or Path('cloud_performance_report.json' if args.cloud else 'cloud_performance_offline_report.json')
        output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(result,indent=2))
        return 0 if result['passed'] else 1
    except Exception as exc:
        print('Probe failed before report completion: '+type(exc).__name__+' (check explicit direct Neon TLS URL, Upstash TLS URL and local dependencies)',file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
