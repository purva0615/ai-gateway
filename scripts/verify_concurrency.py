"""Explicit integration test runner. Never calls an external inference provider."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone, timedelta
import importlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
from time import monotonic
from unittest.mock import patch
import uuid

from sqlalchemy import event, select, text
from sqlalchemy.engine import make_url


def settings():
    result = {}
    for raw in Path('.env').read_text(encoding='utf-8-sig').splitlines():
        line = raw.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            result[k.strip()] = v.strip()
    return result


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def race(functions):
    barrier = threading.Barrier(len(functions), timeout=15)
    def worker(fn):
        barrier.wait()
        return fn()
    with ThreadPoolExecutor(max_workers=len(functions)) as pool:
        futures = [pool.submit(worker, fn) for fn in functions]
        return [f.result(timeout=60) for f in futures]




def safe_exception(exc):
    """Allowlisted structure only; never print driver text or SQL parameters."""
    import re
    orig = getattr(exc, 'orig', None)
    state = getattr(orig, 'sqlstate', None) or getattr(exc, 'sqlstate', None)
    return {'exception': type(exc).__name__,
            'driver_exception': type(orig).__name__ if orig is not None else None,
            'sqlstate': state if isinstance(state, str) and re.fullmatch(r'[0-9A-Z]{5}', state) else None}


def verify_duplicate_settlement(Session, app_id, *, verbose=False):
    """Two separate sessions compete for one committed reservation."""
    from gateway.db import Attempt, Counter, RequestLog
    from gateway.quota import Reservation, settle
    started = monotonic()
    lock = threading.Lock()
    def log(stage, **fields):
        if verbose:
            with lock:
                print('Settlement diagnostic: '+json.dumps({'stage':stage,
                    'elapsed_ms':round((monotonic()-started)*1000,2), **fields}), flush=True)
    def step(stage, fn):
        log(stage+'.start')
        try:
            result = fn()
        except Exception as exc:
            log(stage+'.error', **safe_exception(exc))
            raise
        log(stage+'.done')
        return result
    ticket=Reservation(uuid.uuid4().hex,100,'settle:day','settle:month','settle:provider')
    rid=uuid.uuid4().hex
    def seed():
        with Session.begin() as session:
            step('seed.connection',session.connection)
            session.add(RequestLog(id=rid,app_id=app_id,requested='fake'))
            step('seed.request_flush',session.flush)
            session.add(Attempt(id=ticket.attempt_id,request_id=rid,provider='groq',model='fake',status='reserved'))
            session.add_all([Counter(id=k,value=100) for k in (ticket.app_day,ticket.app_month,ticket.provider_day)])
            step('seed.attempt_counters_flush',session.flush)
            log('seed.commit.start')
        log('seed.commit.done')
    step('seed',seed)
    def settle_once(worker):
        def run():
            with Session.begin() as session:
                step(worker+'.connection',session.connection)
                result=step(worker+'.settle',lambda: settle(session,ticket,status='success',elapsed=1,
                    usage=(20,10,False),cost=None,trusted_total=30,release_unused=True))
                log(worker+'.commit.start',settled=result)
            log(worker+'.commit.done',settled=result)
            return result
        return step(worker,run)
    results=step('race',lambda:race([lambda:settle_once('worker1'),lambda:settle_once('worker2')]))
    log('race.results',outcomes=results)
    check(sorted(results)==[False,True],'Duplicate settlement not prevented')
    def readback():
        with Session() as session:
            step('readback.connection',session.connection)
            rows=step('readback.counters',lambda:dict(session.execute(select(Counter.id,Counter.value).where(
                Counter.id.in_((ticket.app_day,ticket.app_month,ticket.provider_day)))).all()))
            attempt=step('readback.attempt',lambda:session.get(Attempt,ticket.attempt_id))
            values=[rows.get(k) for k in (ticket.app_day,ticket.app_month,ticket.provider_day)]
            log('readback.values',counters=values,attempt_status=attempt.status if attempt else None)
            check(values==[30,30,100],'Duplicate or incorrect refund')
            check(attempt is not None and attempt.status=='success' and attempt.app_accounted_tokens==30
                  and attempt.provider_accounted_tokens==100 and attempt.trusted_total_tokens==30,
                  'Settlement attempt accounting incorrect')
    step('readback',readback)


def safe_response_summary(response):
    """Only fixed error categories, status, scope and locally generated IDs."""
    from gateway.telemetry import quota_scope
    from scripts.performance_diagnostics import response_category
    status=response.status_code
    try:
        body=response.json()
    except ValueError:
        body=None
    error=body.get('error') if isinstance(body,dict) else None
    scope=quota_scope(error.get('quota_scope')) if isinstance(error,dict) else None
    rid=response.headers.get('x-request-id','')
    if len(rid)!=32 or any(c not in '0123456789abcdef' for c in rid):
        rid=None
    return {'status':status,'quota_scope':scope,'category':('success' if status==200 else
            'quota_rejected' if status==429 and scope else response_category(status,body)),
            'request_id':rid}


def check_responses(responses, expected, message):
    if sorted(r.status_code for r in responses)!=sorted(expected):
        print('Response diagnostics: '+json.dumps([safe_response_summary(r) for r in responses]),flush=True)
        raise AssertionError(message)


def probe_postgres_upsert(Session, Counter):
    """Observe old INSERT rowcount and verify explicit RETURNING in isolated schema.

    All changes roll back. Do not print SQL, driver messages, or credentials.
    """
    from sqlalchemy.dialects.postgresql import insert
    key='upsert-probe:'+uuid.uuid4().hex
    with Session() as session:
        try:
            def old_statement(amount):
                return insert(Counter).values(id=key,value=amount).on_conflict_do_update(
                    index_elements=['id'],set_={'value':Counter.value+amount},
                    where=Counter.value<=10-amount)
            old_result=session.execute(old_statement(6))
            old_count=getattr(old_result,'rowcount',None)
            old_value=session.scalar(select(Counter.value).where(Counter.id==key))
            print('Legacy UPSERT probe: '+json.dumps({'insert_rowcount':old_count,
                'stored_value':old_value}),flush=True)
            check(old_value==6,'Legacy UPSERT did not insert expected value')
            def returned(amount):
                stmt=insert(Counter.__table__).values(id=key,value=amount).on_conflict_do_update(
                    index_elements=['id'],set_={'value':Counter.value+amount},
                    where=Counter.value<=10-amount).returning(Counter.id)
                return session.execute(stmt).scalar_one_or_none()
            check(returned(4)==key,'RETURNING exact-limit update failed')
            check(returned(1) is None,'RETURNING over-limit rejection failed')
            check(session.scalar(select(Counter.value).where(Counter.id==key))==10,'RETURNING counter value incorrect')
            print('PostgreSQL UPSERT RETURNING probe: passed',flush=True)
        finally:
            session.rollback()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--sqlite', action='store_true', help='Offline runner smoke test')
    mode.add_argument('--postgres', action='store_true', help='Create and drop a temporary PostgreSQL schema')
    parser.add_argument('--redis', action='store_true', help='Also test configured Redis with temporary TTL keys')
    parser.add_argument('--settlement-only', action='store_true', help='Run only direct duplicate settlement in isolated database')
    args = parser.parse_args()
    if args.settlement_only and args.redis:
        parser.error('--settlement-only does not use Redis')
    if args.redis and not args.postgres:
        parser.error('--redis requires --postgres')
    cfg = settings() if args.postgres else {}
    url = (os.getenv('CONCURRENCY_DATABASE_URL') or cfg.get('DATABASE_URL')) if args.postgres else None
    redis_url = cfg.get('REDIS_URL') if args.redis else None
    if args.postgres:
        if not url or (make_url(url).get_backend_name() != 'postgresql' and not url.startswith('postgres://')):
            parser.error('A PostgreSQL DATABASE_URL is required')
        if '-pooler' in (make_url(url).host or ''):
            parser.error('Use a direct (non-pooler) connection in CONCURRENCY_DATABASE_URL; do not change .env')
    if args.redis and not redis_url:
        parser.error('REDIS_URL missing in .env')
    # Do not inherit live model settings or credentials. The global application
    # constructed on import uses a temporary SQLite location, not Neon.
    with tempfile.TemporaryDirectory(prefix='gateway-concurrency-') as directory:
        os.environ.update({'DATA_DIR':directory,'DATABASE_URL':'sqlite:///'+str(Path(directory)/'unused.db'),
                           'ADMIN_TOKEN':secrets.token_urlsafe(40),'APP_ENV':'development','ABUSE_DISTRIBUTED':'0','MODELS_JSON':'[]',
                           'SEMANTIC_CACHE':'0','SEMANTIC_CACHE_REUSE':'0','EMBEDDING_FREE_CONFIRMED':'0',
                           'PGVECTOR_ENABLED':'0','REPORT_SCHEDULER_ENABLED':'0','SIMULATE_GROQ_FAILURE':'0','RECONCILE_APP_TOKENS':'1',
                           'GROQ_DAILY_TOKEN_LIMIT':'50000','GROQ_DAILY_REQUEST_LIMIT':'100', 'GROQ_RPM':'100'})
        os.environ.pop('REDIS_URL',None)
        from gateway import main as gateway
        from gateway.db import Base, Application, Attempt, Counter, RequestLog, Cache, connect
        from gateway.config import Model
        from gateway.quota import Reservation, settle
        from gateway.providers import estimate_payload
        from fastapi.testclient import TestClient
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        url = url or 'sqlite:///'+str(Path(directory)/'test.db')
        schema = 'gw_verify_'+uuid.uuid4().hex
        root, _ = connect(url)
        engines = []
        created = False
        def scoped():
            engine, session = connect(url)
            engines.append(engine)
            if args.postgres:
                @event.listens_for(engine, 'begin')
                def isolate(conn):
                    # Transaction-local setting also avoids leaking a search path.
                    conn.exec_driver_sql(f'SET LOCAL search_path TO {schema}')
                    conn.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
                    conn.exec_driver_sql("SET LOCAL statement_timeout = '20s'")
                    check(conn.scalar(text('SELECT current_schema()')) == schema, 'Schema isolation failed')
            return engine, session
        class Fake:
            async def generate(self, model, payload):
                await asyncio.sleep(.15)
                return {'choices':[{'message':{'role':'assistant','content':'test'},'finish_reason':'stop'}],
                        'usage':{'prompt_tokens':20,'completion_tokens':10,'total_tokens':30}}
        payload={'model':'fake','messages':[{'role':'user','content':'hello'}],'max_tokens':128}
        amount=estimate_payload(gateway.Chat.model_validate(payload).model_dump(exclude_none=True))+128
        admin={'Authorization':'Bearer '+os.environ['ADMIN_TOKEN']}
        endpoint='/v1/chat/completions'
        def pass_line(name): print('[PASS] '+name,flush=True)
        def total(S,prefix):
            with S() as s:
                return sum(x.value for x in s.scalars(select(Counter).where(Counter.id.startswith(prefix))))
        try:
            if args.postgres:
                with root.begin() as conn:
                    conn.exec_driver_sql(f'CREATE SCHEMA {schema}')
                created=True
                print('Temporary schema: '+schema,flush=True)
            eng,S=scoped()
            Base.metadata.create_all(eng)
            if args.settlement_only:
                print('Settlement-only: no Redis, HTTP clients or inference calls',flush=True)
                app_id=uuid.uuid4().hex
                with S.begin() as session:
                    session.add(Application(id=app_id,name='settlement-test'))
                verify_duplicate_settlement(S,app_id,verbose=True)
                pass_line('Concurrent duplicate settlement protection')
                print('SETTLEMENT-ONLY CHECK PASSED',flush=True)
                return
            # Verify vector migration against an empty, isolated schema; require
            # the existing extension, never install or modify it in public.
            if args.postgres:
                with root.connect() as conn:
                    ext=conn.scalar(text("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector'"))
                    check(ext=='public','Expected existing pgvector extension in public')
                    check(conn.scalar(text("SELECT count(*) FROM pg_constraint WHERE conrelid=to_regclass('public.cache_vectors') AND confrelid=to_regclass('public.cache_entries') AND contype='f' AND confdeltype='c' AND convalidated"))==1,'Live public cascade constraint missing')
                with eng.begin() as conn:
                    conn.exec_driver_sql(f'SET LOCAL search_path TO {schema}, public')
                    migration=importlib.import_module('migrations.versions.0002_pgvector_cache')
                    with Operations.context(MigrationContext.configure(conn)):
                        migration.upgrade()
                    aid=uuid.uuid4().hex; cid=uuid.uuid4().hex
                    conn.execute(Application.__table__.insert().values(id=aid,name='vector-test'))
                    conn.execute(Cache.__table__.insert().values(id=cid,app_id=aid,scope='test',response='{}',expires=0))
                    conn.execute(text('INSERT INTO cache_vectors(id,embedding) VALUES (:id,CAST(:v AS vector))'),{'id':cid,'v':'[1,'+','.join(['0']*767)+']'})
                    conn.execute(text('DELETE FROM cache_entries WHERE id=:id'),{'id':cid})
                    check(conn.scalar(text('SELECT count(*) FROM cache_vectors WHERE id=:id'),{'id':cid})==0,'Cascade failed')
                pass_line('Live constraint inspection and isolated pgvector cascade')
                probe_postgres_upsert(S,Counter)
            registry={'fake':Model('fake','groq','fake-model',free_confirmed=True)}
            # Two independent app objects, event loops, locks and database pools.
            def build():
                with patch.object(gateway,'connect',side_effect=lambda _=None:scoped()):
                    return gateway.create_app(database_url=url,registry=registry,provider_override={'groq':Fake()})
            if redis_url: os.environ['REDIS_URL']=redis_url
            with ExitStack() as stack:
                c1=stack.enter_context(TestClient(build())); c2=stack.enter_context(TestClient(build()))
                def app(name,**opts):
                    r=c1.post('/admin/apps',headers=admin,json={'name':name,'rpm':100,**opts});check(r.status_code==201,'App creation failed')
                    a=r.json()['id'];r=c1.post('/admin/apps/'+a+'/keys',headers=admin);check(r.status_code==201,'Key creation failed')
                    k=r.json();return a,k['id'],{'Authorization':'Bearer '+k['key']}
                def send(c,h): return c.post(endpoint,headers=h,json=payload)
                aid,kid,h=app('competing',daily_tokens=amount,monthly_tokens=amount*10)
                # First request leaves 30 consumed, so a second full reservation
                # cannot fit even if the first finishes before it reaches admission.
                rs=race([lambda:send(c1,h),lambda:send(c2,h)])
                check_responses(rs,[200,429],'Expected exactly one admission and one rejection')
                if next(r for r in rs if r.status_code==429).json()['error'].get('quota_scope')!='application_daily_tokens':
                    print('Response diagnostics: '+json.dumps([safe_response_summary(r) for r in rs]),flush=True)
                    raise AssertionError('Wrong rejection scope')
                check(total(S,aid+':day:')==30 and total(S,aid+':month:')==30,'Actual application usage not reconciled')
                check(total(S,'provider:groq:day:')==amount and total(S,'provider:groq:req:')==1,'Provider counters not conservative')
                pass_line('Two-instance quota competition and simulated usage reconciliation')
                bid,_,bh=app('monthly',daily_tokens=amount*10,monthly_tokens=1)
                r=send(c2,bh);check(r.status_code==429 and r.json()['error']['quota_scope']=='application_monthly_tokens','Monthly quota not enforced')
                check(total(S,bid+':day:')==0 and total(S,bid+':month:')==0,'Partial quota update')
                check(total(S,'provider:groq:req:')==1,'Rejected request consumed provider allowance')
                pass_line('Monthly quota rejection rolls back daily reservation')
                cid,_,ch=app('independent',daily_tokens=amount*10)
                check(send(c2,ch).status_code==200 and total(S,cid+':day:')==30 and total(S,aid+':day:')==30,'Application isolation failed')
                pass_line('Independent application accounting')
                # Competing tenants share the simulated provider's allowance.
                left,_,lh=app('provider-left'); right,_,rh=app('provider-right')
                before=total(S,'provider:groq:req:')
                os.environ['GROQ_DAILY_REQUEST_LIMIT']=str(before+1)
                try:
                    rs=race([lambda:send(c1,lh),lambda:send(c2,rh)])
                    check_responses(rs,[200,429],'Shared provider limit not enforced')
                    check(next(r for r in rs if r.status_code==429).json()['error']['quota_scope']=='provider_daily_requests','Wrong provider rejection scope')
                    check(sorted([total(S,left+':day:'),total(S,right+':day:')])==[0,30],'Rejected tenant reservation not rolled back')
                    check(total(S,'provider:groq:req:')==before+1,'Shared provider request counter incorrect')
                finally:
                    os.environ['GROQ_DAILY_REQUEST_LIMIT']='100'
                pass_line('Shared provider quota competition and atomic rollback')
                check(c1.post('/admin/keys/'+kid+'/revoke',headers=admin).status_code==200,'Revocation failed')
                check(c2.get('/v1/models',headers=h).status_code==401,'Revoked key accepted by second instance')
                pass_line('Cross-instance API key revocation')
                print('[START] Concurrent duplicate settlement protection',flush=True)
                verify_duplicate_settlement(S,aid,verbose=True)
                pass_line('Concurrent duplicate settlement protection')
                # Exercise actual notification writes from independent Gateway
                # instances, using the same isolated synthetic provider.
                nid,_,nh=app('notification-race',daily_tokens=amount*10,monthly_tokens=amount*10)
                r=c1.put('/v1/notifications/settings',headers=nh,json={'enabled':True,'daily_threshold':1,'monthly_threshold':1})
                check(r.status_code==200,'Notification settings failed')
                rs=race([lambda:send(c1,nh),lambda:send(c2,nh)])
                check_responses(rs,[200,200],'Notification test inference failed')
                notices=c2.get('/v1/notifications',headers=nh).json()['records']
                check(len(notices)==2 and {n['window'] for n in notices}=={'day','month'},'Duplicate or missing concurrent warning')
                pass_line('Cross-instance concurrent budget notification deduplication')
                from gateway import reports as cr
                rid,_,rheader=app('report-race')
                first=datetime(2025,1,2,8,59,tzinfo=timezone.utc)
                with S.begin() as session:
                    cr.save_settings(session,rid,cr.SettingsInput(enabled=True,frequency='daily',local_time='09:00',timezone='UTC'),first)
                due=first+timedelta(minutes=1)
                results=race([lambda:cr.run_due(c1.app.state.session,due),lambda:cr.run_due(c2.app.state.session,due)])
                check(sum(results)==1,'Concurrent schedule claim failed')
                history=c2.get('/v1/reports',headers=rheader).json()['records']
                check(len(history)==1 and history[0]['source']=='scheduled','Duplicate or missing scheduled report')
                pass_line('Cross-instance scheduled report slot deduplication')
                def manual(c):
                    return c.post('/v1/reports/generate?start=2025-01-01&end=2025-01-02',headers=rheader)
                rs=race([lambda:manual(c1),lambda:manual(c2)])
                check(all(r.status_code==200 for r in rs) and rs[0].json()['id']==rs[1].json()['id'],'Manual report idempotency failed')
                check(len(c1.get('/v1/reports',headers=rheader).json()['records'])==2,'Unexpected report count')
                pass_line('Cross-instance manual report idempotency')
                # Retry with a fresh tenant if a request batch straddles a fixed
                # UTC minute. Never reset or alter Redis keys to make a test pass.
                for trial in range(3):
                    did,_,dh=app('rate-test-'+str(trial),rpm=2)
                    minute=datetime.now(timezone.utc).strftime('%Y%m%d%H%M')
                    rs=race([lambda:send(c1,dh),lambda:send(c2,dh),lambda:send(c1,dh),lambda:send(c2,dh)])
                    if datetime.now(timezone.utc).strftime('%Y%m%d%H%M')==minute:
                        break
                    print('Rate test crossed UTC minute; retrying with fresh test tenant',flush=True)
                else:
                    raise AssertionError('Rate test could not complete inside a UTC minute')
                check_responses(rs,[200,200,429,429],'Rate limit result differs')
                check(all(r.json()['error']['quota_scope']=='application_rpm' for r in rs if r.status_code==429),'Wrong rate rejection scope')
                pass_line(('Redis' if redis_url else 'Database')+' cross-instance fixed-window rate limiting')
        finally:
            print('[CLEANUP] Disposing isolated database pools',flush=True)
            for engine in engines: engine.dispose()
            try:
                if created:
                    # Exact generated identifier only; no existing schema is dropped.
                    with root.begin() as conn:
                        conn.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')
                    print('Temporary schema removed: '+schema)
            finally:
                root.dispose()
        print('ALL CHECKS PASSED ('+('PostgreSQL' if args.postgres else 'SQLite')+(' + Redis' if redis_url else '')+')')


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        # Avoid printing driver exceptions that might expose connection details.
        print('Failure classification: '+json.dumps(safe_exception(exc)),flush=True)
        print('FAILED: '+type(exc).__name__ + (': '+str(exc) if isinstance(exc,AssertionError) else ' (connection or execution error; inspect locally)'))
        raise SystemExit(1) from None
