"""Failure-path tests with local SQLite and mocked external services only."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError

from gateway import main
from gateway.config import Model
from gateway.db import Attempt, Counter, RequestLog
from gateway.providers import Compatible, ProviderError, estimate_payload

ADMIN = {'Authorization': 'Bearer test-admin-token-0000000000000000000000'}
URL = '/v1/chat/completions'
BODY = {'messages': [{'role': 'user', 'content': 'test'}], 'max_tokens': 64}
MODELS = {'first': Model('first', 'groq', 'test-first'),
          'second': Model('second', 'gemini', 'test-second')}

class Fake:
    def __init__(self):
        self.calls = 0
        self.error = None
        self.stream_mode = 'complete'
        self.started = None
        self.closed = False
    async def generate(self, model, payload):
        self.calls += 1
        if self.started is not None:
            self.started.set()
            await asyncio.Event().wait()
        if self.error:
            raise self.error
        return {'choices': [{'message': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}}
    async def stream(self, model, payload):
        self.calls += 1
        try:
            if self.stream_mode == 'early':
                raise ProviderError(504, 'upstream_timeout', True)
            yield {'choices': [{'delta': {'content': 'ok'}, 'finish_reason': None}]}
            if self.stream_mode == 'late':
                raise ProviderError(502, 'upstream_network', True)
            if self.stream_mode == 'truncated':
                return
            if self.stream_mode == 'cancel':
                self.started.set()
                await asyncio.Event().wait()
            yield {'choices': [{'delta': {}, 'finish_reason': 'stop'}],
                   'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}}
        finally:
            self.closed = True

@pytest.fixture
def factory(tmp_path, monkeypatch):
    for key in ('DATABASE_URL', 'REDIS_URL', 'MODELS_JSON'):
        monkeypatch.delenv(key, raising=False)
    for key, value in {'APP_ENV':'development', 'ADMIN_TOKEN':ADMIN['Authorization'][7:],
                       'SEMANTIC_CACHE':'0', 'RECONCILE_APP_TOKENS':'1', 'SIMULATE_GROQ_FAILURE':'0'}.items():
        monkeypatch.setenv(key, value)
    for provider in ('GROQ','GEMINI'):
        for suffix, value in [('RPM','100'),('DAILY_REQUEST_LIMIT','100'),('DAILY_TOKEN_LIMIT','100000')]:
            monkeypatch.setenv(provider+'_'+suffix,value)
    first, second = Fake(), Fake()
    app = main.create_app('sqlite:///'+str(tmp_path/'fault.db'), registry=MODELS,
                          provider_override={'groq':first,'gemini':second})
    return app, first, second

@pytest.fixture
def setup(factory):
    app, first, second = factory
    with TestClient(app) as client:
        aid = client.post('/admin/apps', headers=ADMIN, json={'name':'FaultTest','rpm':100}).json()['id']
        key = client.post('/admin/apps/'+aid+'/keys',headers=ADMIN).json()['key']
        yield client, app, first, second, {'Authorization':'Bearer '+key}, aid

def send(setup, **extra):
    c, _, _, _, h, _ = setup
    return c.post(URL, headers=h, json={**BODY, **extra})

def accounting(app, aid):
    with app.state.session() as s:
        attempts = [(x.provider,x.status) for x in s.scalars(select(Attempt).order_by(Attempt.created))]
        counters = {x.id:x.value for x in s.scalars(select(Counter))}
        requests = [x.status for x in s.scalars(select(RequestLog))]
    return attempts, sum(v for k,v in counters.items() if k.startswith(aid+':day:')), requests

def reservation():
    return estimate_payload(BODY)+BODY['max_tokens']

@pytest.mark.parametrize('status,code',[(504,'upstream_timeout'),(503,'upstream_503'),(429,'upstream_429')])
def test_retryable_auto_fallback(setup,status,code):
    _,app,a,b,_,aid=setup
    a.error=ProviderError(status,code,True)
    r=send(setup)
    assert r.status_code==200 and r.json()['model']=='second'
    assert (a.calls,b.calls)==(1,1)
    assert accounting(app,aid)==([('groq',code),('gemini','success')],reservation()+15,['success'])

def test_auth_failure_no_fallback(setup):
    _,app,a,b,_,aid=setup
    a.error=ProviderError(401,'upstream_401',False)
    assert send(setup).status_code==502
    assert (a.calls,b.calls)==(1,0)
    assert accounting(app,aid)==([('groq','upstream_401')],reservation(),['failed'])

def test_explicit_no_fallback(setup):
    _,app,a,b,_,aid=setup
    a.error=ProviderError(504,'upstream_timeout',True)
    assert send(setup,model='first').status_code==503
    assert (a.calls,b.calls)==(1,0)
    assert accounting(app,aid)[1]==reservation()

def test_all_providers_fail(setup):
    _,app,a,b,_,aid=setup
    a.error=b.error=ProviderError(503,'upstream_503',True)
    assert send(setup).status_code==503
    assert (a.calls,b.calls)==(1,1)
    assert accounting(app,aid)[1:]==(2*reservation(),['failed'])

def test_redis_outage_blocks_inference(setup):
    c,app,a,b,h,aid=setup
    fake=SimpleNamespace(eval=AsyncMock(side_effect=TimeoutError('sensitive connection info')),aclose=AsyncMock())
    app.state.redis=fake
    r=send(setup)
    assert r.status_code==503 and r.json()['error']['message']=='Rate limiter unavailable'
    assert 'sensitive' not in r.text and a.calls==b.calls==0
    assert accounting(app,aid)==([],0,[])

def fail_sql(engine, fragment):
    def fail(conn,cursor,statement,parameters,context,executemany):
        if fragment.lower() in statement.lower():
            raise OperationalError('sensitive sql',{},RuntimeError('secret-url'))
    event.listen(engine,'before_cursor_execute',fail)
    return fail

@pytest.mark.parametrize('fragment',['FROM api_keys','INSERT INTO counters','UPDATE attempts'])
def test_database_failure(setup,fragment,caplog):
    _,app,a,b,_,aid=setup
    engine=app.state.session.kw['bind']
    handler=fail_sql(engine,fragment)
    try:
        r=send(setup)
        assert r.status_code==503 and r.json()['error']['message']=='Database unavailable'
        assert 'secret-url' not in r.text and 'secret-url' not in caplog.text
    finally:
        event.remove(engine,'before_cursor_execute',handler)
    assert b.calls==0
    if fragment=='UPDATE attempts':
        assert a.calls==1
        assert accounting(app,aid)==([('groq','reserved')],reservation(),['failed'])
    else:
        assert a.calls==0 and accounting(app,aid)[1]==0

def test_stream_fallback_before_first_chunk(setup):
    _,app,a,b,_,aid=setup
    a.stream_mode='early'
    r=send(setup,stream=True)
    assert r.status_code==200 and '[DONE]' in r.text and '"model":"second"' in r.text
    assert (a.calls,b.calls)==(1,1)
    assert accounting(app,aid)[1:]==(reservation()+15,['success'])

@pytest.mark.parametrize('mode',['late','truncated'])
def test_stream_no_fallback_after_output(setup,mode):
    _,app,a,b,_,aid=setup
    a.stream_mode=mode
    r=send(setup,stream=True)
    assert r.status_code==200 and '"error"' in r.text and '[DONE]' not in r.text
    assert (a.calls,b.calls)==(1,0)
    assert accounting(app,aid)[1:]==(reservation(),['failed'])

def test_stream_settlement_outage_has_no_done(setup):
    _,app,a,b,_,aid=setup
    engine=app.state.session.kw['bind']; handler=fail_sql(engine,'UPDATE attempts')
    try:
        r=send(setup,stream=True)
        assert r.status_code==200 and 'Database unavailable' in r.text and '[DONE]' not in r.text
    finally:
        event.remove(engine,'before_cursor_execute',handler)
    assert (a.calls,b.calls)==(1,0)
    assert accounting(app,aid)==([('groq','reserved')],reservation(),['failed'])

@pytest.mark.asyncio
@pytest.mark.parametrize('stream',[False,True])
async def test_task_cancellation_preserves_reservation(factory,stream):
    app,a,b=factory
    a.started=asyncio.Event()
    if stream: a.stream_mode='cancel'
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
            aid=(await c.post('/admin/apps',headers=ADMIN,json={'name':'CancelTest'})).json()['id']
            key=(await c.post('/admin/apps/'+aid+'/keys',headers=ADMIN)).json()['key']
            h={'Authorization':'Bearer '+key}
            task=asyncio.create_task(c.post(URL,headers=h,json={**BODY,'stream':stream}))
            await asyncio.wait_for(a.started.wait(),3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task,3)
            assert a.calls==1 and b.calls==0
            assert accounting(app,aid)==([('groq','reserved')],reservation(),['failed'])
            if stream: assert a.closed

@pytest.mark.asyncio
@pytest.mark.parametrize('status,retryable',[(401,False),(403,False),(429,True),(503,True)])
async def test_adapter_http_error_mapping(status,retryable,monkeypatch):
    monkeypatch.setenv('SIMULATE_GROQ_FAILURE','0')
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(status))) as client:
        with pytest.raises(ProviderError) as exc:
            await Compatible(client).generate(MODELS['first'],BODY)
        assert (exc.value.status,exc.value.retryable)==(status,retryable)

@pytest.mark.asyncio
async def test_adapter_timeout(monkeypatch):
    monkeypatch.setenv('SIMULATE_GROQ_FAILURE','0')
    def handler(req): raise httpx.ReadTimeout('private URL',request=req)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ProviderError) as exc:
            await Compatible(client).generate(MODELS['first'],BODY)
        assert (exc.value.status,exc.value.code,exc.value.retryable)==(504,'upstream_timeout',True)

@pytest.mark.asyncio
@pytest.mark.parametrize('body',[[],{'choices':[None]},{'choices':[{}]},{'choices':[]}])
async def test_malformed_completion(body,monkeypatch):
    monkeypatch.setenv('SIMULATE_GROQ_FAILURE','0')
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,json=body))) as client:
        with pytest.raises(ProviderError) as exc:
            await Compatible(client).generate(MODELS['first'],BODY)
        assert exc.value.code=='malformed_upstream'

@pytest.mark.asyncio
@pytest.mark.parametrize('body',['data: {"choices":[null]}\n\n','data: []\n\n','data: {"choices":[{"delta":{}}]}\n\n'])
async def test_malformed_or_incomplete_provider_stream(body):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,text=body))) as client:
        with pytest.raises(ProviderError) as exc:
            async for _ in Compatible(client).stream(MODELS['first'],BODY): pass
        assert exc.value.code in {'malformed_stream','incomplete_stream'}

@pytest.mark.parametrize('stream',[False,True])
def test_provider_deadline(setup,monkeypatch,stream):
    _,app,a,b,_,aid=setup
    if stream:
        monkeypatch.setattr(main,'STREAM_TIMEOUT_SECONDS',.02)
        a.stream_mode='cancel'
        # The fake blocks after its first chunk. No fallback is allowed.
        a.started=SimpleNamespace(set=lambda:None)
        r=send(setup,stream=True)
        assert r.status_code==200 and 'upstream_timeout' in r.text and '[DONE]' not in r.text
        assert (a.calls,b.calls)==(1,0) and a.closed
        assert accounting(app,aid)==([('groq','upstream_timeout')],reservation(),['failed'])
    else:
        monkeypatch.setattr(main,'GENERATION_TIMEOUT_SECONDS',.02)
        a.started=SimpleNamespace(set=lambda:None)
        r=send(setup)
        assert r.status_code==200 and r.json()['model']=='second'
        assert (a.calls,b.calls)==(1,1)
        assert accounting(app,aid)==([('groq','upstream_timeout'),('gemini','success')],reservation()+15,['success'])


def test_cooldown_skips_failed_model(setup):
    _,app,a,b,_,aid=setup
    a.error=ProviderError(503,'upstream_503',True)
    assert send(setup).json()['model']=='second'
    assert send(setup).json()['model']=='second'
    assert (a.calls,b.calls)==(1,2)
    assert accounting(app,aid)[1]==reservation()+30


@pytest.mark.asyncio
async def test_adapter_network_failure(monkeypatch):
    monkeypatch.setenv('SIMULATE_GROQ_FAILURE','0')
    def handler(req): raise httpx.ConnectError('private URL',request=req)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ProviderError) as exc:
            await Compatible(client).generate(MODELS['first'],BODY)
        assert (exc.value.status,exc.value.code,exc.value.retryable)==(502,'upstream_network',True)
