"""Privacy, correlation, durable accounting and schema compatibility tests."""
import asyncio
import importlib
import json
import logging
from pathlib import Path
import re
from unittest.mock import AsyncMock
from types import SimpleNamespace

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from gateway.main import create_app
from gateway.db import Attempt, RequestLog
from gateway.config import Model
from gateway.providers import ProviderError, Demo

ADMIN = {'Authorization':'Bearer test-admin-token-0000000000000000000000'}
URL = '/v1/chat/completions'
LOGGER = 'uvicorn.error.gateway.telemetry'
BODY = {'messages':[{'role':'user','content':'private-content-marker'}], 'max_tokens':64}

class Fake:
    def __init__(self):
        self.mode = 'success'
        self.report = {'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}
        self.started = None
    async def generate(self, m, p):
        if self.mode == 'failure': raise ProviderError(503,'upstream_503',True)
        if self.mode == 'cancel':
            self.started.set()
            await asyncio.Event().wait()
        return {'choices':[{'message':{'role':'assistant','content':'private-response-marker'},'finish_reason':'stop'}],
                'usage':self.report}
    async def stream(self, m, p):
        yield {'choices':[{'delta':{'role':'assistant'},'finish_reason':None}]}
        await asyncio.sleep(.015)
        yield {'choices':[{'delta':{'content':'private-response-marker'},'finish_reason':None}]}
        if self.mode == 'failure': raise ProviderError(502,'upstream_network',True)
        yield {'choices':[{'delta':{},'finish_reason':'stop'}],'usage':self.report}

@pytest.fixture
def factory(tmp_path, monkeypatch):
    for k in ('DATABASE_URL','REDIS_URL','MODELS_JSON'):
        monkeypatch.delenv(k,raising=False)
    for k,v in {'APP_ENV':'development','ADMIN_TOKEN':ADMIN['Authorization'][7:],
                'SEMANTIC_CACHE':'0','SEMANTIC_CACHE_REUSE':'0','RECONCILE_APP_TOKENS':'1',
                'SIMULATE_GROQ_FAILURE':'0'}.items(): monkeypatch.setenv(k,v)
    for name in ('GROQ','GEMINI','DEMO'):
        for suffix,value in [('RPM','100'),('DAILY_REQUEST_LIMIT','100'),('DAILY_TOKEN_LIMIT','1000000')]:
            monkeypatch.setenv(name+'_'+suffix,value)
    a,b=Fake(),Fake()
    models={'first':Model('first','groq','fake-a',tools=True,json_output=True),
            'second':Model('second','gemini','fake-b',tools=True,json_output=True),
            'demo-primary':Model('demo-primary','demo','demo-primary',tools=True,json_output=True)}
    app=create_app('sqlite:///'+str(tmp_path/'obs.db'),registry=models,provider_override={'groq':a,'gemini':b})
    return app,a,b

def make(c,name,**extra):
    r=c.post('/admin/apps',headers=ADMIN,json={'name':name,'rpm':100,**extra})
    assert r.status_code==201,r.text
    aid=r.json()['id']
    r=c.post('/admin/apps/'+aid+'/keys',headers=ADMIN);assert r.status_code==201
    return aid,{'Authorization':'Bearer '+r.json()['key']}

@pytest.fixture
def setup(factory):
    app,a,b=factory
    with TestClient(app) as c:
        aid,h=make(c,'owner')
        yield c,app,a,b,aid,h

def chat(setup,**extra):
    c,_,_,_,_,h=setup
    return c.post(URL,headers=h,json={**BODY,**extra})

def detail(setup,r):
    c,_,_,_,_,h=setup
    return c.get('/v1/telemetry/'+r.headers['X-Request-ID'],headers=h).json()

def events(caplog):
    return [json.loads(x.getMessage()) for x in caplog.records if x.name==LOGGER]

def test_request_id_and_metadata(setup,caplog):
    c,_,_,_,aid,h=setup
    caplog.set_level(logging.INFO,logger=LOGGER)
    r=c.post(URL+'?secret-query-marker=abc',headers={**h,'X-Request-ID':'spoofed-id-marker'},json=BODY)
    assert r.status_code==200
    rid=r.headers['X-Request-ID'];assert re.fullmatch('[0-9a-f]{32}',rid)
    assert r.json()['gateway']['request_id']==rid
    d=detail(setup,r)
    assert d['id']==rid and d['app_id']==aid and d['outcome']=='success'
    assert d['max_output_tokens']==64 and d['estimated_input_tokens']>0
    assert d['streamed'] is False and d['first_output_ms'] is None
    assert not d['tools_requested'] and not d['structured_output_requested']
    e=next(x for x in events(caplog) if x['request_id']==rid)
    assert e['route']=='chat' and e['app_id']==aid and e['http_status']==200
    assert e['inference_outcome']=='success' and e['transport_complete'] and e['duration_ms']>=0
    for forbidden in ('private-content-marker','private-response-marker','secret-query-marker','spoofed-id-marker',h['Authorization']):
        assert forbidden not in json.dumps(events(caplog)) and forbidden not in json.dumps(d)

def test_attempt_accounting_and_quota_snapshot(setup):
    c,_,_,_,_,h=setup
    r=chat(setup);d=detail(setup,r);a=d['attempts'][0]
    assert a['reserved_tokens']==d['estimated_input_tokens']+64
    assert a['trusted_total_tokens']==15 and a['app_accounted_tokens']==15
    assert a['provider_accounted_tokens']==a['reserved_tokens']
    assert not a['estimated']
    t=c.get('/v1/telemetry',headers=h).json()
    assert t['schema_version']==1 and len(t['records'])==1
    assert t['quota_snapshot']['day']=={'limit':20000,'accounted_tokens':15,'remaining_tokens':19985}
    assert t['quota_snapshot']['month']['accounted_tokens']==15

def test_fallback_attempt_accounting(setup):
    _,_,a,_,_,_=setup;a.mode='failure'
    r=chat(setup);d=detail(setup,r)
    assert d['outcome']=='success' and d['selected']=='second'
    first,second=d['attempts'];assert first['status']=='upstream_503'
    assert first['trusted_total_tokens'] is None and first['app_accounted_tokens']==first['reserved_tokens']
    assert second['app_accounted_tokens']==15

def test_untrusted_usage_retains_reservation(setup):
    _,_,a,_,_,_=setup;a.report={'prompt_tokens':10,'completion_tokens':5,'total_tokens':1}
    d=detail(setup,chat(setup));a=d['attempts'][0]
    assert a['estimated'] is False  # reported counts are present; total is not trustworthy
    assert a['trusted_total_tokens'] is None and a['app_accounted_tokens']==a['reserved_tokens']

def test_estimated_usage_retains_reservation(setup):
    _,_,a,_,_,_=setup;a.report=None
    d=detail(setup,chat(setup));a=d['attempts'][0]
    assert a['estimated'] and a['trusted_total_tokens'] is None
    assert a['app_accounted_tokens']==a['reserved_tokens']

def test_reconciliation_disabled(setup,monkeypatch):
    monkeypatch.setenv('RECONCILE_APP_TOKENS','0')
    a=detail(setup,chat(setup))['attempts'][0]
    assert a['trusted_total_tokens']==15 and a['app_accounted_tokens']==a['reserved_tokens']

def test_provider_reported_overage(setup):
    _,_,a,_,_,_=setup;a.report={'prompt_tokens':10,'completion_tokens':400,'total_tokens':410}
    a=detail(setup,chat(setup))['attempts'][0]
    assert a['reserved_tokens']<410 and a['app_accounted_tokens']==a['provider_accounted_tokens']==410

def test_stream_first_output_and_log(setup,caplog):
    caplog.set_level(logging.INFO,logger=LOGGER)
    r=chat(setup,stream=True);assert '[DONE]' in r.text
    d=detail(setup,r);assert d['streamed'] and d['outcome']=='success'
    assert 10<=d['first_output_ms']<=d['latency']  # role-only first chunk is excluded
    e=next(x for x in events(caplog) if x['request_id']==d['id'])
    assert e['inference_outcome']=='success' and e['transport_complete']

def test_failed_stream_not_http_success(setup,caplog):
    caplog.set_level(logging.INFO,logger=LOGGER)
    _,_,a,_,_,_=setup;a.mode='failure'
    r=chat(setup,stream=True);assert r.status_code==200 and '[DONE]' not in r.text
    d=detail(setup,r);assert d['status']=='failed' and d['outcome']=='stream_failed'
    assert d['first_output_ms'] is not None
    e=next(x for x in events(caplog) if x['request_id']==d['id'])
    assert e['http_status']==200 and e['inference_outcome']=='stream_failed'

def test_initial_rejection_is_log_only(setup,caplog):
    caplog.set_level(logging.INFO,logger=LOGGER)
    c,_,_,_,aid,h=setup
    c.patch('/admin/apps/'+aid,headers=ADMIN,json={'rpm':1})
    assert chat(setup).status_code==200
    r=chat(setup);assert r.status_code==429
    e=next(x for x in events(caplog) if x['request_id']==r.headers['X-Request-ID'])
    assert e['quota_scope']=='application_rpm' and e['app_id']==aid and e['http_status']==429
    assert c.get('/v1/telemetry/'+r.headers['X-Request-ID'],headers=h).status_code==404
    assert len(c.get('/v1/telemetry',headers=h).json()['records'])==1

def test_token_rejection_persisted(setup):
    c,_,_,_,aid,h=setup
    c.patch('/admin/apps/'+aid,headers=ADMIN,json={'daily_tokens':1})
    r=chat(setup);assert r.status_code==429
    d=detail(setup,r);assert d['outcome']=='quota_rejected' and d['quota_scope']=='application_daily_tokens'
    assert d['attempts']==[]
    assert c.get('/v1/telemetry',headers=h).json()['quota_snapshot']['day']['accounted_tokens']==0

def test_stream_token_rejection_persisted(setup):
    c,_,_,_,aid,h=setup
    c.patch('/admin/apps/'+aid,headers=ADMIN,json={'daily_tokens':1})
    r=chat(setup,stream=True);assert r.status_code==200 and '[DONE]' not in r.text
    d=detail(setup,r);assert d['outcome']=='quota_rejected' and d['quota_scope']=='application_daily_tokens'

def test_client_isolation_and_bounds(setup):
    c,_,_,_,aid,h=setup
    _,other=make(c,'other')
    r=chat(setup);rid=r.headers['X-Request-ID']
    assert c.get('/v1/telemetry').status_code==401
    assert c.get('/v1/telemetry/'+rid,headers=other).status_code==404
    assert c.get('/v1/telemetry',headers=other).json()['records']==[]
    assert c.get('/v1/telemetry',headers=other).json()['quota_snapshot']['day']['accounted_tokens']==0
    assert c.get('/v1/telemetry?limit=101',headers=h).status_code==422
    assert c.get('/v1/telemetry?limit=0',headers=h).status_code==422
    assert c.get('/v1/telemetry?limit=1',headers=h).json()['records'][0]['id']==rid
    assert c.get('/v1/telemetry/'+rid,headers=ADMIN).status_code==401

def test_cache_hit_has_no_generation_charge(setup):
    c,_,_,_,aid,h=setup
    c.patch('/admin/apps/'+aid,headers=ADMIN,json={'cache':True})
    def req(): return c.post(URL,headers={**h,'X-Cache-Public':'true'},json=BODY)
    first,second=req(),req();assert first.status_code==second.status_code==200
    d1,d2=detail(setup,first),detail(setup,second)
    assert d1['cache_state']=='miss' and d2['cache_state']=='exact_hit'
    assert d2['cached'] and d2['attempts']==[] and first.headers['X-Request-ID']!=second.headers['X-Request-ID']
    assert second.json()['gateway']['request_id']==second.headers['X-Request-ID']

def test_demo_counts_never_trusted(setup):
    c,_,_,_,aid,h=setup
    c.patch('/admin/apps/'+aid,headers=ADMIN,json={'policy':['demo-primary']})
    d=detail(setup,chat(setup,model='demo-primary'));a=d['attempts'][0]
    assert a['provider']=='demo' and a['estimated'] and a['trusted_total_tokens'] is None
    assert a['reserved_tokens']==a['app_accounted_tokens']

def test_request_capability_flags(setup):
    d=detail(setup,chat(setup,tools=[{'type':'function','function':{'name':'private-tool-name'}}],response_format={'type':'json_object'}))
    assert d['tools_requested'] and d['structured_output_requested']
    assert 'private-tool-name' not in json.dumps(d)

def test_database_settlement_failure_keeps_metadata_atomic(setup):
    c,app,_,_,_,_=setup;engine=app.state.session.kw['bind']
    def fail(conn,cursor,statement,parameters,context,executemany):
        if 'UPDATE attempts' in statement:
            raise OperationalError('secret SQL',{},RuntimeError('secret connection'))
    event.listen(engine,'before_cursor_execute',fail)
    try: r=chat(setup);assert r.status_code==503
    finally: event.remove(engine,'before_cursor_execute',fail)
    d=detail(setup,r);a=d['attempts'][0]
    assert d['outcome']=='database_unavailable' and a['status']=='reserved'
    assert a['app_accounted_tokens']==a['reserved_tokens'] and a['trusted_total_tokens'] is None

def test_unauthenticated_and_invalid_request_correlation(setup,caplog):
    caplog.set_level(logging.INFO,logger=LOGGER)
    c,_,_,_,_,h=setup
    r=c.post(URL,headers={'Authorization':'Bearer secret-invalid-key'},json=BODY)
    assert r.status_code==401
    e=next(x for x in events(caplog) if x['request_id']==r.headers['X-Request-ID'])
    assert e['app_id'] is None and e['http_status']==401
    r=c.post(URL,headers=h,json={'messages':[]});assert r.status_code==422
    assert r.headers['X-Request-ID'] and 'secret-invalid-key' not in caplog.text

@pytest.mark.asyncio
async def test_cancellation_outcome(factory):
    app,a,_=factory;a.mode='cancel';a.started=asyncio.Event()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            aid=(await c.post('/admin/apps',headers=ADMIN,json={'name':'CancelObs'})).json()['id']
            key=(await c.post('/admin/apps/'+aid+'/keys',headers=ADMIN)).json()['key']
            task=asyncio.create_task(c.post(URL,headers={'Authorization':'Bearer '+key},json=BODY))
            await asyncio.wait_for(a.started.wait(),3);task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
            with app.state.session() as s:
                req=s.scalar(select(RequestLog));attempt=s.scalar(select(Attempt))
                assert req.status=='failed' and req.outcome=='cancelled'
                assert attempt.status=='reserved' and attempt.app_accounted_tokens==attempt.reserved_tokens

ROOT=Path(__file__).resolve().parents[1]
MIGRATION=importlib.import_module('migrations.versions.0004_observability')

@pytest.mark.parametrize('existing',[False,True])
def test_schema_upgrade(tmp_path,monkeypatch,existing):
    monkeypatch.chdir(ROOT)
    url='sqlite:///'+(tmp_path/'migration.db').as_posix();monkeypatch.setenv('DATABASE_URL',url)
    cfg=Config(str(ROOT/'alembic.ini'));engine=create_engine(url)
    if existing:
        command.upgrade(cfg,'0003_runtime_prompts')
        with engine.begin() as conn:
            for table,columns in MIGRATION.COLUMNS.items():
                for name,_ in columns:conn.execute(text(f'ALTER TABLE {table} DROP COLUMN {name}'))
            conn.execute(text("INSERT INTO applications(id,name,rpm,daily_tokens,monthly_tokens,policy,cache,enabled,created) VALUES ('legacy','legacy',10,100,1000,'[]',0,1,'old')"))
            conn.execute(text("INSERT INTO requests(id,app_id,requested,status,latency,cached,created) VALUES ('legacy-request','legacy','auto','success',5,0,'old')"))
            conn.execute(text("INSERT INTO attempts(id,request_id,provider,model,status,latency,input_tokens,output_tokens,estimated,created) VALUES ('legacy-attempt','legacy-request','groq','fake','success',3,10,5,0,'old')"))
    command.upgrade(cfg,'head');command.upgrade(cfg,'head')
    with engine.connect() as conn:
        assert conn.scalar(text('SELECT version_num FROM alembic_version'))=='0006_scheduled_reports'
        for table,columns in MIGRATION.COLUMNS.items():
            actual={x['name']:x for x in inspect(conn).get_columns(table)}
            assert all(actual[n]['nullable'] for n,_ in columns)
        if existing:
            assert conn.execute(text('SELECT status,latency,outcome,max_output_tokens FROM requests')).one()==('success',5,None,None)
            assert conn.execute(text('SELECT input_tokens,output_tokens,reserved_tokens,app_accounted_tokens FROM attempts')).one()==(10,5,None,None)
    engine.dispose()
