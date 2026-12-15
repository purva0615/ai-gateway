"""Isolated abuse-prevention tests; no remote Redis, DB or LLM calls."""
import asyncio
import json
import logging
import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event, select

os.environ.setdefault('ADMIN_TOKEN', 'test-admin-token-0000000000000000000000')
from gateway.abuse import AbusePolicy, AbuseLimiter, LocalWindows, AdmissionGate, REDIS_TAKE
from gateway.config import Model
from gateway.db import Attempt, RequestLog, Counter
from gateway.main import create_app
from gateway.providers import Demo

ADMIN = {'Authorization':'Bearer test-admin-token-0000000000000000000000'}
BODY = {'model':'demo-primary','messages':[{'role':'user','content':'synthetic fixture'}],'max_tokens':32}
URL = '/v1/chat/completions'


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for key in ('DATABASE_URL','REDIS_URL','MODELS_JSON','GROQ_API_KEY','GEMINI_API_KEY','OPENAI_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    for key,value in {'APP_ENV':'development','ABUSE_DISTRIBUTED':'0','AUTO_CREATE_SCHEMA':'1',
                      'REPORT_SCHEDULER_ENABLED':'0','SEMANTIC_CACHE':'0','SEMANTIC_CACHE_REUSE':'0',
                      'EMBEDDING_FREE_CONFIRMED':'0','SIMULATE_GROQ_FAILURE':'0','DATA_DIR':str(tmp_path),
                      'ADMIN_TOKEN':ADMIN['Authorization'][7:], 'DEMO_RPM':'120',
                      'DEMO_DAILY_REQUEST_LIMIT':'100','DEMO_DAILY_TOKEN_LIMIT':'1000000'}.items():
        monkeypatch.setenv(key,value)
    monkeypatch.setattr('gateway.main.AbuseLimiter',
                        lambda policy, distributed=False: AbuseLimiter(policy, distributed, clock=lambda:6000))


def make_gateway(tmp_path, policy=None, provider=None):
    return create_app('sqlite:///'+str(tmp_path/'abuse.db'),
                      registry={'demo-primary':Model('demo-primary','demo','demo-primary')},
                      provider_override={'demo':provider or Demo()}, abuse_policy=policy)


def create_owner(c, name):
    r=c.post('/admin/apps',headers=ADMIN,json={'name':name,'rpm':100})
    assert r.status_code==201
    aid=r.json()['id']
    return aid, create_key(c,aid)


def create_key(c,aid):
    r=c.post('/admin/apps/'+aid+'/keys',headers=ADMIN)
    assert r.status_code==201
    return {'Authorization':'Bearer '+r.json()['key']}


@pytest.mark.parametrize('overrides',[{'inference_concurrency':0},{'inference_concurrency':9},
    {'management_concurrency':True},{'max_local_buckets':0},{'client_auth_rpm':100001}])
def test_policy_validation(overrides):
    with pytest.raises(ValueError): AbusePolicy(**overrides)


def test_window_atomic_cardinality_and_reset():
    w=LocalWindows(3)
    assert w.take(1,{'global':5,'a':1})
    assert not w.take(1,{'global':5,'a':1})
    assert w.counts=={'global':1,'a':1}
    assert w.take(1,{'global':5,'b':1})
    assert not w.take(1,{'global':5,'c':1})
    assert w.counts=={'global':2,'a':1,'b':1}
    assert w.take(2,{'global':5,'c':1})
    assert w.counts=={'global':1,'c':1}


@pytest.mark.asyncio
async def test_auth_peer_and_global_limits_independent_admin_and_reset():
    now=[6000]
    p=AbusePolicy(client_auth_rpm=3,client_peer_rpm=2,admin_auth_rpm=2,admin_peer_rpm=2)
    limiter=AbuseLimiter(p,clock=lambda:now[0])
    def req(host): return SimpleNamespace(client=SimpleNamespace(host=host),headers={'X-Forwarded-For':'untrusted'})
    await limiter.authenticate(req('peer-one'),'client')
    await limiter.authenticate(req('peer-one'),'client')
    with pytest.raises(HTTPException) as exc: await limiter.authenticate(req('peer-one'),'client')
    assert exc.value.status_code==429 and exc.value.abuse_scope=='client_auth'
    # A rejected peer does not consume the global allowance.
    await limiter.authenticate(req('peer-two'),'client')
    with pytest.raises(HTTPException) as exc: await limiter.authenticate(req('peer-three'),'client')
    assert exc.value.status_code==429
    await limiter.authenticate(req('peer-one'),'admin')
    assert all('peer-one' not in k and 'untrusted' not in k for k in limiter.windows.counts)
    now[0]+=60
    await limiter.authenticate(req('peer-one'),'client')


class RedisDouble:
    """Models the atomic script contract; not a Redis/Lua execution engine."""
    def __init__(self): self.counts={}; self.calls=[]
    async def eval(self,script,numkeys,key,limit):
        assert script==REDIS_TAKE and numkeys==1
        self.calls.append((key,limit))
        n=self.counts.get(key,0)
        if n>=limit: return 0
        self.counts[key]=n+1
        return 1
    async def aclose(self): pass


@pytest.mark.asyncio
async def test_shared_limits_across_two_instances():
    p=AbusePolicy(client_auth_rpm=2,client_peer_rpm=2,application_management_rpm=1)
    a,b=(AbuseLimiter(p,True,clock=lambda:6000) for _ in range(2))
    redis=RedisDouble()
    request=SimpleNamespace(client=SimpleNamespace(host='local-peer'))
    await a.authenticate(request,'client',redis)
    await b.authenticate(request,'client',redis)
    with pytest.raises(HTTPException) as exc: await b.authenticate(request,'client',redis)
    assert exc.value.status_code==429 and exc.value.abuse_scope=='client_auth'
    await a.management(redis,'app-one')
    with pytest.raises(HTTPException) as exc: await b.management(redis,'app-one')
    assert exc.value.abuse_scope=='application_management'
    await b.management(redis,'app-two')
    assert all('local-peer' not in key for key,_ in redis.calls)
    assert len(redis.counts)==3


@pytest.mark.asyncio
@pytest.mark.parametrize('result',[None,True,2,'1',TimeoutError('secret error'),ConnectionError('secret error')])
async def test_distributed_invalid_reply_or_outage_fails_closed(result):
    redis=SimpleNamespace(eval=AsyncMock(side_effect=result if isinstance(result,Exception) else None,
                                        return_value=result))
    limiter=AbuseLimiter(AbusePolicy(),True)
    with pytest.raises(HTTPException) as exc: await limiter.management(redis,'app-one')
    assert exc.value.status_code==503 and exc.value.abuse_scope=='abuse_limiter_unavailable'
    assert 'secret' not in exc.value.detail


@pytest.mark.asyncio
async def test_distributed_missing_redis_fails_closed():
    limiter=AbuseLimiter(AbusePolicy(),True)
    with pytest.raises(HTTPException) as exc: await limiter.management(None,'app-one')
    assert exc.value.status_code==503


def test_auth_throttle_before_database_and_log_privacy(tmp_path,caplog):
    p=AbusePolicy(client_auth_rpm=10,client_peer_rpm=2)
    app=make_gateway(tmp_path,p)
    statements=[]
    engine=app.state.session.kw['bind']
    def observe(conn,cursor,statement,parameters,context,executemany): statements.append(statement)
    with TestClient(app) as c:
        caplog.set_level(logging.INFO,logger='uvicorn.error.gateway.telemetry')
        event.listen(engine,'before_cursor_execute',observe)
        try:
            for n in range(2):
                r=c.get('/v1/models',headers={'Authorization':'Bearer fixture-invalid-'+str(n)})
                assert r.status_code==401
            r=c.get('/v1/models',headers={'Authorization':'Bearer fixture-invalid-final','X-Forwarded-For':'spoof-peer'})
            assert r.status_code==429 and r.json()['error']['abuse_scope']=='client_auth'
            assert r.headers['Retry-After']=='60' and r.headers['Cache-Control']=='no-store'
            assert len(statements)==2 and all('FROM api_keys' in s for s in statements)
            logs=[json.loads(x.getMessage()) for x in caplog.records if x.name=='uvicorn.error.gateway.telemetry']
            last=next(x for x in logs if x['request_id']==r.headers['X-Request-ID'])
            assert last['abuse_scope']=='client_auth' and last['quota_scope'] is None
            assert 'fixture-invalid' not in json.dumps(logs) and 'spoof-peer' not in json.dumps(logs)
        finally: event.remove(engine,'before_cursor_execute',observe)


def test_management_shared_by_keys_isolated_by_app_and_separate_from_chat(tmp_path):
    app=make_gateway(tmp_path,AbusePolicy(application_management_rpm=2))
    with TestClient(app) as c:
        aid,h=create_owner(c,'owner'); second=create_key(c,aid); _,other=create_owner(c,'other')
        assert c.get('/v1/models',headers=h).status_code==200
        assert c.get('/v1/usage',headers=second).status_code==200
        r=c.get('/v1/analytics/usage',headers=h)
        assert r.status_code==429 and r.json()['error']['abuse_scope']=='application_management'
        # Legacy optimisation must not invoke the provider after management rejection.
        assert c.post('/v1/optimisation',headers=h).status_code==429
        with app.state.session() as s:
            assert s.scalars(select(Attempt)).all()==[] and s.scalars(select(RequestLog)).all()==[]
            assert s.scalars(select(Counter)).all()==[]
        assert c.get('/v1/models',headers=other).status_code==200
        assert c.post(URL,headers=h,json=BODY).status_code==200
        assert c.get('/v1/models',headers=h).status_code==429


def test_admin_management_distinct_from_auth_and_public_probes(tmp_path):
    app=make_gateway(tmp_path,AbusePolicy(admin_management_rpm=2))
    with TestClient(app) as c:
        assert c.get('/admin/apps',headers=ADMIN).status_code==200
        assert c.get('/metrics',headers=ADMIN).status_code==200
        r=c.get('/admin/models',headers=ADMIN)
        assert r.status_code==429 and r.json()['error']['abuse_scope']=='admin_management'
        assert c.get('/admin/models',headers={'Authorization':'Bearer invalid'}).status_code==401
        assert c.get('/health').status_code==200 and c.get('/ready').status_code==200


def test_distributed_http_outage_blocks_before_auth_lookup(tmp_path,monkeypatch):
    monkeypatch.setenv('ABUSE_DISTRIBUTED','1')
    app=make_gateway(tmp_path)
    engine=app.state.session.kw['bind']; statements=[]
    def observe(conn,cursor,statement,parameters,context,executemany): statements.append(statement)
    with TestClient(app) as c:
        event.listen(engine,'before_cursor_execute',observe)
        try:
            r=c.get('/v1/models',headers={'Authorization':'Bearer fixture-invalid'})
            assert r.status_code==503 and r.json()['error']['abuse_scope']=='abuse_limiter_unavailable'
            assert statements==[]
        finally: event.remove(engine,'before_cursor_execute',observe)
        app.state.redis=RedisDouble()
        assert c.get('/admin/apps',headers=ADMIN).status_code==200
        assert len(app.state.redis.calls)==2


@pytest.mark.parametrize('mode,setting', [('development','bad'),('production','0')])
def test_configuration_rejects_invalid_or_insecure_production(tmp_path,monkeypatch,mode,setting):
    monkeypatch.setenv('APP_ENV',mode);monkeypatch.setenv('ABUSE_DISTRIBUTED',setting)
    with pytest.raises(RuntimeError): make_gateway(tmp_path)


@pytest.mark.parametrize('path,category',[(URL,'inference'),('/v1/optimisation','inference'),
    ('/admin/apps','management'),('/metrics','management'),('/v1/reports','management'),
    ('/ready','probe'),('/health','probe'),('/static/app.js','public'),('/unknown','public')])
def test_admission_categories(path,category):
    assert AdmissionGate.category({'path':path})==category
    assert AdmissionGate.category({'path':'/prefix'+path,'root_path':'/prefix'})==category


@pytest.mark.asyncio
async def test_admission_prebody_independent_classes_and_cancellation():
    entered=asyncio.Event(); release=asyncio.Event(); calls=[]
    async def inner(scope,receive,send):
        calls.append(scope['path'])
        if scope['path']==URL:
            entered.set(); await release.wait()
        await send({'type':'http.response.start','status':200,'headers':[]})
        await send({'type':'http.response.body','body':b'ok'})
    gate=AdmissionGate(inner,AbusePolicy(inference_concurrency=1))
    async def request(path,output):
        async def receive(): raise AssertionError('Should not consume request body')
        async def send(message): output.append(message)
        await gate({'type':'http','path':path},receive,send)
    first=asyncio.create_task(request(URL,[]))
    try:
        await asyncio.wait_for(entered.wait(),2)
        out=[];await request(URL,out)
        assert out[0]['status']==503 and dict(out[0]['headers'])[b'retry-after']==b'2'
        assert calls==[URL]
        out=[];await request('/ready',out);assert out[0]['status']==200
        assert gate.active['inference']==1
    finally:
        first.cancel()
        with pytest.raises(asyncio.CancelledError): await first
    assert gate.active['inference']==0
    release.set();out=[];await request(URL,out);assert out[0]['status']==200
    assert not any(gate.active.values())


class HeldDemo(Demo):
    def __init__(self): self.entered=asyncio.Event();self.hold=True;self.calls=0;self.closed=False
    async def generate(self,model,payload):
        self.calls+=1
        if self.hold:
            self.entered.set();await asyncio.Event().wait()
        return await super().generate(model,payload)
    async def stream(self,model,payload):
        self.calls+=1
        try:
            yield {'choices':[{'delta':{'content':'fixture'},'finish_reason':None}]}
            if self.hold:
                self.entered.set();await asyncio.Event().wait()
            yield {'choices':[{'delta':{},'finish_reason':'stop'}]}
        finally: self.closed=True


@pytest.mark.asyncio
@pytest.mark.parametrize('stream',[False,True])
async def test_inference_overload_before_quota_and_slot_recovers_after_cancellation(tmp_path,stream):
    provider=HeldDemo();app=make_gateway(tmp_path,AbusePolicy(inference_concurrency=1),provider)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            a=await c.post('/admin/apps',headers=ADMIN,json={'name':'capacity','rpm':100})
            k=await c.post('/admin/apps/'+a.json()['id']+'/keys',headers=ADMIN)
            h={'Authorization':'Bearer '+k.json()['key']}
            first=asyncio.create_task(c.post(URL,headers=h,json={**BODY,'stream':stream}))
            try:
                await asyncio.wait_for(provider.entered.wait(),5)
                blocked=await c.post(URL,headers=h,json=BODY)
                assert blocked.status_code==503 and blocked.json()['error']['abuse_scope']=='inference_capacity'
                assert blocked.headers['Retry-After']=='2' and blocked.headers['X-Request-ID']
                assert (await c.get('/health')).status_code==200
                assert (await c.get('/v1/models',headers=h)).status_code==200
                assert provider.calls==1
                with app.state.session() as s:
                    assert len(s.scalars(select(RequestLog)).all())==1
                    assert len(s.scalars(select(Attempt)).all())==1
            finally:
                first.cancel()
                with pytest.raises(asyncio.CancelledError): await asyncio.wait_for(first,5)
            if stream: assert provider.closed
            provider.hold=False
            recovered=await c.post(URL,headers=h,json={**BODY,'stream':stream})
            assert recovered.status_code==200
            if stream: assert '[DONE]' in recovered.text
            assert provider.calls==2


@pytest.mark.parametrize('kind,path', [('management','/admin/apps'),('public','/static/app.js'),('probe','/ready')])
@pytest.mark.asyncio
async def test_noninference_capacity_is_bounded_and_releases_on_error(kind,path):
    entered=asyncio.Event(); release=asyncio.Event()
    async def downstream(scope,receive,send):
        entered.set();await release.wait();raise RuntimeError('synthetic failure')
    policy=replace(AbusePolicy(), **{kind+'_concurrency':1})
    gate=AdmissionGate(downstream,policy)
    async def receive(): raise AssertionError('Rejected request must not read body')
    output=[]
    async def send(message): output.append(message)
    scope={'type':'http','path':path}
    first=asyncio.create_task(gate(scope,receive,send))
    try:
        await asyncio.wait_for(entered.wait(),2)
        await gate(dict(scope),receive,send)
        assert output[0]['status']==503
        assert json.loads(output[1]['body'])['error']['abuse_scope']==kind+'_capacity'
        assert gate.active[kind]==1
    finally:
        release.set()
        with pytest.raises(RuntimeError,match='synthetic failure'): await first
    assert gate.active[kind]==0


def test_production_defaults_to_shared_limits_without_explicit_flag(tmp_path,monkeypatch):
    from test_production_security import configure_production, mock_database, fake_redis
    configure_production(monkeypatch, admin=ADMIN['Authorization'][7:])
    mock_database(monkeypatch,tmp_path)
    redis=RedisDouble(); redis.ping=AsyncMock(return_value=True)
    fake_redis(monkeypatch,redis)
    app=create_app()
    with TestClient(app) as c:
        # Redis loss after startup must still fail closed.
        app.state.redis=None
        try:
            assert c.get('/admin/apps',headers=ADMIN).status_code==503
        finally:
            app.state.redis=redis
        assert c.get('/admin/apps',headers=ADMIN).status_code==200
        assert len(redis.calls)==2
